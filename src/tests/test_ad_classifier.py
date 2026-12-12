from collections.abc import Generator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from jinja2 import Template
from litellm.exceptions import InternalServerError
from litellm.types.utils import Choices

from app.extensions import db
from app.models import Feed, Identification, ModelCall, Post, TranscriptSegment
from app.writer.client import writer_client
from podcast_processor.ad_classifier import (
    AdClassifier,
    ClassificationIncompleteError,
    InvalidModelOutputError,
)
from podcast_processor.model_output import (
    AdSegmentPrediction,
    AdSegmentPredictionList,
)
from shared.config import Config
from shared.test_utils import create_standard_test_config

VALID_RESPONSE = '{"ad_segments": [{"segment_offset": 1.0, "confidence": 0.9}]}'


@pytest.fixture
def app() -> Generator[Flask, None, None]:
    """Create and configure a Flask app for testing."""
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    with app.app_context():
        db.init_app(app)
        db.create_all()
        yield app


@pytest.fixture
def test_config() -> Config:
    return create_standard_test_config()


@pytest.fixture
def mock_db_session() -> MagicMock:
    """Create a mock database session"""
    mock_session = MagicMock()
    mock_session.add = MagicMock()
    mock_session.add_all = MagicMock()
    mock_session.commit = MagicMock()
    mock_session.rollback = MagicMock()
    return mock_session


@pytest.fixture
def test_classifier(test_config: Config) -> AdClassifier:
    """Create an AdClassifier with default dependencies"""
    return AdClassifier(config=test_config)


@pytest.fixture
def test_classifier_with_mocks(
    test_config: Config, mock_db_session: MagicMock
) -> AdClassifier:
    """Create an AdClassifier with mock dependencies"""
    mock_model_call_query = MagicMock()
    mock_identification_query = MagicMock()

    return AdClassifier(
        config=test_config,
        model_call_query=mock_model_call_query,
        identification_query=mock_identification_query,
        db_session=mock_db_session,
    )


def test_call_model(test_config: Config, app: Flask) -> None:
    """Test the _call_model method with mocked litellm"""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)

        # Create and persist a ModelCall row (writer_client local fallback updates by id)
        dummy_model_call = ModelCall(
            post_id=0,
            model_name=test_config.llm_model,
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=0,
            status="pending",
        )
        db.session.add(dummy_model_call)
        db.session.commit()

        # Create a mock message and choice directly
        mock_message = MagicMock()
        mock_message.content = VALID_RESPONSE

        mock_choice = MagicMock(spec=Choices)
        mock_choice.message = mock_message

        mock_response = MagicMock()
        mock_response.choices = [mock_choice]

        # Patch the litellm.completion function for this test
        with patch("litellm.completion", return_value=mock_response):
            # Call the method
            response = classifier._call_model(
                model_call_obj=dummy_model_call,
                system_prompt="test system prompt",
            )

            # Verify response
            assert response == VALID_RESPONSE
            refreshed = db.session.get(ModelCall, dummy_model_call.id)
            assert refreshed is not None
            assert refreshed.status == "success"
            assert refreshed.response == VALID_RESPONSE


def test_call_model_persists_token_usage(test_config: Config, app: Flask) -> None:
    """A successful LLM call should persist prompt/completion/total tokens on
    the ModelCall row so the debug modal can display them alongside service tier.
    """
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)

        dummy_model_call = ModelCall(
            post_id=0,
            model_name=test_config.llm_model,
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=0,
            status="pending",
        )
        db.session.add(dummy_model_call)
        db.session.commit()

        mock_message = MagicMock()
        mock_message.content = VALID_RESPONSE
        mock_choice = MagicMock(spec=Choices)
        mock_choice.message = mock_message
        mock_response = MagicMock()
        mock_response.choices = [mock_choice]
        # LiteLLM exposes cached prompt hits under
        # usage.prompt_tokens_details.cached_tokens.
        mock_response.usage = SimpleNamespace(
            prompt_tokens=120,
            prompt_tokens_details=SimpleNamespace(cached_tokens=30),
            completion_tokens=45,
            total_tokens=165,
        )

        with patch("litellm.completion", return_value=mock_response):
            classifier._call_model(
                model_call_obj=dummy_model_call,
                system_prompt="sys",
            )

        refreshed = db.session.get(ModelCall, dummy_model_call.id)
        assert refreshed is not None
        assert refreshed.status == "success"
        assert refreshed.prompt_tokens == 120
        assert refreshed.cached_prompt_tokens == 30
        assert refreshed.completion_tokens == 45
        assert refreshed.total_tokens == 165


def test_call_model_retry_on_internal_error(test_config: Config, app: Flask) -> None:
    """Test that _call_model retries on InternalServerError"""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)

        dummy_model_call = ModelCall(
            post_id=0,
            model_name=test_config.llm_model,
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=0,
            status="pending",
        )
        db.session.add(dummy_model_call)
        db.session.commit()

        # Create a mock message and choice directly
        mock_message = MagicMock()
        mock_message.content = VALID_RESPONSE

        mock_choice = MagicMock(spec=Choices)
        mock_choice.message = mock_message

        mock_response = MagicMock()
        mock_response.choices = [mock_choice]

        # First call fails, second succeeds
        mock_completion_side_effects = [
            InternalServerError(
                message="test error",
                llm_provider="test_provider",
                model="test_model",
            ),
            mock_response,
        ]

        # Patch time.sleep to avoid waiting during tests
        with (
            patch("time.sleep"),
            patch(
                "litellm.completion", side_effect=mock_completion_side_effects
            ) as mocked_completion,
        ):
            response = classifier._call_model(
                model_call_obj=dummy_model_call,
                system_prompt="test system prompt",
            )

            assert response == VALID_RESPONSE
            assert mocked_completion.call_count == 2
            refreshed = db.session.get(ModelCall, dummy_model_call.id)
            assert refreshed is not None
            assert refreshed.status == "success"
            assert refreshed.response == VALID_RESPONSE
            assert refreshed.retry_attempts == 2


def _persisted_model_call(test_config: Config) -> ModelCall:
    model_call = ModelCall(
        post_id=0,
        model_name=test_config.llm_model,
        prompt="test prompt",
        first_segment_sequence_num=0,
        last_segment_sequence_num=0,
        status="pending",
    )
    db.session.add(model_call)
    db.session.commit()
    return model_call


def _completion(content: str, finish_reason: str = "stop") -> MagicMock:
    mock_choice = MagicMock(spec=Choices)
    mock_choice.message = MagicMock()
    mock_choice.message.content = content
    mock_choice.finish_reason = finish_reason
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    return mock_response


def test_call_model_retries_truncated_response(test_config: Config, app: Flask) -> None:
    """A response cut off at max_tokens is retried instead of stored as success."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        model_call = _persisted_model_call(test_config)
        # Parseable content: only finish_reason marks it as cut off.
        truncated = _completion('{"ad_segments": []}', "length")

        with (
            patch("time.sleep"),
            patch(
                "litellm.completion",
                side_effect=[truncated, _completion(VALID_RESPONSE)],
            ) as mocked_completion,
        ):
            response = classifier._call_model(
                model_call_obj=model_call, system_prompt="test system prompt"
            )

        assert response == VALID_RESPONSE
        assert mocked_completion.call_count == 2
        db.session.expire_all()
        refreshed = db.session.get(ModelCall, model_call.id)
        assert refreshed is not None
        assert refreshed.status == "success"
        assert refreshed.response == VALID_RESPONSE


@pytest.mark.parametrize(
    "content",
    ["no json here", '{"ad_segments": "invalid"}'],
    ids=["no_json", "schema_invalid"],
)
def test_call_model_unparseable_response_exhausts_retries(
    test_config: Config, app: Flask, content: str
) -> None:
    """Unparseable output never becomes a successful (empty) classification."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        model_call = _persisted_model_call(test_config)

        with (
            patch("time.sleep"),
            patch(
                "litellm.completion", return_value=_completion(content)
            ) as mocked_completion,
            pytest.raises(InvalidModelOutputError),
        ):
            classifier._call_model(
                model_call_obj=model_call,
                system_prompt="test system prompt",
                max_retries=2,
            )

        assert mocked_completion.call_count == 2
        db.session.expire_all()
        refreshed = db.session.get(ModelCall, model_call.id)
        assert refreshed is not None
        assert refreshed.status == "failed_retries"
        assert refreshed.response is None


def test_call_model_retries_response_without_content(
    test_config: Config, app: Flask
) -> None:
    """A response without content is retried instead of failing permanently."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        model_call = _persisted_model_call(test_config)
        empty = _completion(VALID_RESPONSE)
        empty.choices[0].message.content = None

        with (
            patch("time.sleep"),
            patch(
                "litellm.completion", side_effect=[empty, _completion(VALID_RESPONSE)]
            ) as mocked_completion,
        ):
            response = classifier._call_model(
                model_call_obj=model_call, system_prompt="test system prompt"
            )

        assert response == VALID_RESPONSE
        assert mocked_completion.call_count == 2


def _single_segment() -> list[TranscriptSegment]:
    return [
        TranscriptSegment(
            id=1,
            post_id=1,
            sequence_num=0,
            start_time=0.0,
            end_time=10.0,
            text="Test segment 1",
        )
    ]


@pytest.mark.parametrize(
    "model_call",
    [
        ModelCall(id=7, post_id=1, status="failed_retries"),
        # Stored as success before responses were validated
        ModelCall(id=7, post_id=1, status="success", response="no json here"),
        ModelCall(
            id=7, post_id=1, status="success", response='{"ad_segments": "invalid"}'
        ),
        ModelCall(id=7, post_id=1, status="success", response=""),
    ],
    ids=[
        "failed_call",
        "stored_unparseable_success",
        "stored_schema_invalid_success",
        "stored_empty_success",
    ],
)
def test_classify_fails_when_a_chunk_has_no_usable_response(
    test_config: Config, app: Flask, model_call: ModelCall
) -> None:
    """A chunk without a usable answer must fail classification, not pass as ad-free."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        post = Post(id=1, title="Test Post")
        segments = _single_segment()

        with (
            patch.object(
                classifier, "_get_or_create_model_call", return_value=model_call
            ),
            patch.object(classifier, "_perform_llm_call"),
            pytest.raises(ClassificationIncompleteError, match=r"\[7\]"),
        ):
            classifier.classify(
                transcript_segments=segments,
                system_prompt="test system prompt",
                user_prompt_template=Template("{{ podcast_title }}"),
                post=post,
            )


def test_classify_reports_only_the_failed_chunk(app: Flask) -> None:
    """With one good and one failed chunk, only the failed one is reported."""
    config = create_standard_test_config(
        num_segments_to_input_to_prompt=1, max_overlap_segments=0
    )
    with app.app_context():
        classifier = AdClassifier(config=config, db_session=db.session)
        post = Post(id=1, title="Test Post")
        segments = [
            TranscriptSegment(
                id=seq + 1,
                post_id=1,
                sequence_num=seq,
                start_time=seq * 10.0,
                end_time=seq * 10.0 + 10.0,
                text=f"Test segment {seq}",
            )
            for seq in range(2)
        ]
        calls = {
            0: ModelCall(
                id=5, post_id=1, status="success", response='{"ad_segments": []}'
            ),
            1: ModelCall(id=6, post_id=1, status="failed_retries"),
        }

        def model_call_for(**kwargs: object) -> ModelCall:
            return calls[cast(int, kwargs["first_seq_num"])]

        with (
            patch.object(
                classifier, "_get_or_create_model_call", side_effect=model_call_for
            ),
            patch.object(classifier, "_perform_llm_call"),
            pytest.raises(ClassificationIncompleteError, match=r"1 chunk.*\[6\]"),
        ):
            classifier.classify(
                transcript_segments=segments,
                system_prompt="test system prompt",
                user_prompt_template=Template("{{ podcast_title }}"),
                post=post,
            )


def test_classify_accepts_valid_empty_result(test_config: Config, app: Flask) -> None:
    """A valid answer without ads is a successful classification, not a failure."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        no_ads = ModelCall(
            id=5, post_id=1, status="success", response='{"ad_segments": []}'
        )

        with (
            patch.object(classifier, "_get_or_create_model_call", return_value=no_ads),
            patch.object(classifier, "_perform_llm_call"),
        ):
            # Must not raise ClassificationIncompleteError
            classifier.classify(
                transcript_segments=_single_segment(),
                system_prompt="test system prompt",
                user_prompt_template=Template("{{ podcast_title }}"),
                post=Post(id=1, title="Test Post"),
            )


def test_call_model_does_not_retry_filtered_response(
    test_config: Config, app: Flask
) -> None:
    """A content-filtered answer fails permanently instead of passing or retrying."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        model_call = _persisted_model_call(test_config)

        with (
            patch("time.sleep"),
            patch(
                "litellm.completion",
                return_value=_completion('{"ad_segments": []}', "content_filter"),
            ) as mocked_completion,
            pytest.raises(RuntimeError, match="content_filter"),
        ):
            classifier._call_model(
                model_call_obj=model_call, system_prompt="test system prompt"
            )

        assert mocked_completion.call_count == 1
        db.session.expire_all()
        refreshed = db.session.get(ModelCall, model_call.id)
        assert refreshed is not None
        assert refreshed.status == "failed_permanent"


def test_call_model_marks_retrying_during_backoff(
    test_config: Config, app: Flask
) -> None:
    """During retryable-error backoff the ModelCall row should reflect
    `status="retrying"` (with attempt-annotated error_message) instead of
    sitting silently at `pending`. Regression test for the user-visible
    "stuck at pending while we're actually mid-retry" UX issue.
    """
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)

        dummy_model_call = ModelCall(
            post_id=0,
            model_name=test_config.llm_model,
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=0,
            status="pending",
        )
        db.session.add(dummy_model_call)
        db.session.commit()

        success_message = MagicMock()
        success_message.content = VALID_RESPONSE
        success_choice = MagicMock(spec=Choices)
        success_choice.message = success_message
        success_response = MagicMock()
        success_response.choices = [success_choice]

        side_effects = [
            InternalServerError(
                message="503 service unavailable",
                llm_provider="gemini",
                model="gemini-3-flash-preview",
            ),
            success_response,
        ]

        captured_statuses: list[str | None] = []
        original_update = writer_client.update

        def capture_update(
            model_name: str, model_id: int, fields: dict, wait: bool = True
        ):  # type: ignore[no-untyped-def]
            if (
                model_name == "ModelCall"
                and "error_message" in fields
                and fields.get("status") == "retrying"
            ):
                captured_statuses.append(fields.get("error_message"))
            return original_update(model_name, model_id, fields, wait=wait)

        with (
            patch("time.sleep"),
            patch("litellm.completion", side_effect=side_effects),
            patch.object(writer_client, "update", side_effect=capture_update),
        ):
            response = classifier._call_model(
                model_call_obj=dummy_model_call,
                system_prompt="sys",
            )

        assert response == VALID_RESPONSE
        # At least one retrying transition was persisted with an attempt-annotated
        # message like "Retrying (1/5): 503 service unavailable".
        assert captured_statuses, (
            "expected status=retrying update during backoff; got none"
        )
        first = captured_statuses[0] or ""
        assert "Retrying" in first
        assert "503" in first or "service unavailable" in first.lower()
        # Final row must reflect terminal success, not retrying.
        db.session.refresh(dummy_model_call)
        assert dummy_model_call.status == "success"


def test_perform_llm_call_reraises_permanent_failure(
    test_config: Config, app: Flask
) -> None:
    """A non-retryable LLM failure must escape `_perform_llm_call` so the
    enclosing classify run fails the job. Previously it was swallowed with
    a log line, which produced zero-ad runs marked successful when e.g.
    litellm rejected an unsupported param.
    """
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        # Skip the TestWhisperConfig short-circuit so _call_model runs.
        classifier.config.whisper = MagicMock()

        dummy_model_call = ModelCall(
            post_id=0,
            model_name="gemini/some-model",
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=0,
            status="pending",
        )
        db.session.add(dummy_model_call)
        db.session.commit()

        # ValueError isn't in the retryable set, so _call_model re-raises.
        with patch(
            "litellm.completion",
            side_effect=ValueError("UnsupportedParamsError: service_tier"),
        ):
            with pytest.raises(ValueError, match="UnsupportedParamsError"):
                classifier._perform_llm_call(
                    model_call=dummy_model_call,
                    system_prompt="sys",
                )

        refreshed = db.session.get(ModelCall, dummy_model_call.id)
        assert refreshed is not None
        assert refreshed.status == "failed_permanent"


def test_invalid_output_quoting_429_uses_normal_backoff(
    test_config: Config, app: Flask
) -> None:
    """Model text in an invalid answer must not trigger the rate-limit backoff."""
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        model_call = _persisted_model_call(test_config)

        with (
            patch("time.sleep") as mocked_sleep,
            patch(
                "litellm.completion",
                side_effect=[
                    _completion("error 429: rate limit"),
                    _completion(VALID_RESPONSE),
                ],
            ),
        ):
            classifier._call_model(
                model_call_obj=model_call, system_prompt="test system prompt"
            )

        mocked_sleep.assert_called_once_with(1)


def test_process_chunk(test_config: Config, app: Flask) -> None:
    """Test processing a chunk of transcript segments"""
    with app.app_context():
        # Create mocks
        mock_db_session = MagicMock()
        mock_model_call_query = MagicMock()

        # Create the classifier with our mocks
        classifier = AdClassifier(
            config=test_config,
            model_call_query=mock_model_call_query,
            db_session=mock_db_session,
        )

        # Create test data
        post = Post(id=1, title="Test Post")
        segments = [
            TranscriptSegment(
                id=1,
                post_id=1,
                sequence_num=0,
                start_time=0.0,
                end_time=10.0,
                text="Test segment 1",
            ),
            TranscriptSegment(
                id=2,
                post_id=1,
                sequence_num=1,
                start_time=10.0,
                end_time=20.0,
                text="Test segment 2",
            ),
        ]

        # Create a proper Jinja2 Template object
        user_template = Template("Test template: {{ podcast_title }}")

        user_prompt = classifier._generate_user_prompt(
            current_chunk_db_segments=segments,
            post=post,
            user_prompt_template=user_template,
            includes_start=True,
            includes_end=True,
        )

        # Create an actual ModelCall instance instead of a MagicMock
        model_call = ModelCall(
            post_id=1,
            model_name=test_config.llm_model,
            prompt="test prompt",
            first_segment_sequence_num=0,
            last_segment_sequence_num=1,
            status="success",
            response='{"ad_segments": []}',
        )

        # Use patch.multiple to mock multiple methods with a single context manager
        mock_get_model_call = MagicMock(return_value=model_call)
        mock_process_response = MagicMock(return_value=segments)

        with patch.multiple(
            classifier,
            _get_or_create_model_call=mock_get_model_call,
            _process_successful_response=mock_process_response,
        ):
            result = classifier._process_chunk(
                chunk_segments=segments,
                system_prompt="test system prompt",
                post=post,
                user_prompt_str=user_prompt,
            )

            mock_get_model_call.assert_called_once()
            mock_process_response.assert_called_once()
            assert result == segments


def test_compute_next_overlap_segments_includes_context(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    segments = [
        TranscriptSegment(
            id=i + 1,
            post_id=1,
            sequence_num=i,
            start_time=float(i),
            end_time=float(i + 1),
            text=f"Segment {i}",
        )
        for i in range(6)
    ]

    identified_segments = [segments[2], segments[3], segments[4]]

    result = classifier._compute_next_overlap_segments(
        chunk_segments=segments,
        identified_segments=identified_segments,
        max_overlap_segments=6,
    )

    assert [seg.sequence_num for seg in result] == [0, 1, 2, 3, 4, 5]


def test_compute_next_overlap_segments_respects_cap(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    segments = [
        TranscriptSegment(
            id=i + 1,
            post_id=1,
            sequence_num=i,
            start_time=float(i),
            end_time=float(i + 1),
            text=f"Segment {i}",
        )
        for i in range(6)
    ]
    identified_segments = [segments[2], segments[3], segments[4]]

    result = classifier._compute_next_overlap_segments(
        chunk_segments=segments,
        identified_segments=identified_segments,
        max_overlap_segments=2,
    )

    assert [seg.sequence_num for seg in result] == [4, 5]


def test_compute_next_overlap_segments_baseline_overlap_without_ads(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    segments = [
        TranscriptSegment(
            id=i + 1,
            post_id=1,
            sequence_num=i,
            start_time=float(i),
            end_time=float(i + 1),
            text=f"Segment {i}",
        )
        for i in range(8)
    ]

    result = classifier._compute_next_overlap_segments(
        chunk_segments=segments, identified_segments=[], max_overlap_segments=4
    )

    assert [seg.sequence_num for seg in result] == [4, 5, 6, 7]


def test_create_identifications_skips_existing_ad_label(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    mock_query = classifier.identification_query
    mock_query.filter_by.return_value.first.return_value = MagicMock()

    segment = TranscriptSegment(
        id=1,
        post_id=1,
        sequence_num=0,
        start_time=0.0,
        end_time=10.0,
        text="Test segment",
    )
    prediction_list = AdSegmentPredictionList(
        ad_segments=[AdSegmentPrediction(segment_offset=0.0, confidence=0.9)]
    )
    model_call = ModelCall(
        post_id=1,
        model_name=classifier.config.llm_model,
        prompt="prompt",
        first_segment_sequence_num=0,
        last_segment_sequence_num=0,
    )

    created_count, matched_segments = classifier._create_identifications(
        prediction_list=prediction_list,
        current_chunk_db_segments=[segment],
        model_call=model_call,
    )

    assert created_count == 0
    assert matched_segments == [segment]
    cast(MagicMock, classifier.db_session.add).assert_not_called()


def test_build_chunk_payload_trims_for_token_limit(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    classifier.config.processing.num_segments_to_input_to_prompt = 3
    classifier.config.processing.max_overlap_segments = 5
    classifier.config.llm_max_input_tokens_per_call = 1000

    overlap_segments = [
        TranscriptSegment(
            id=1,
            post_id=1,
            sequence_num=0,
            start_time=0.0,
            end_time=1.0,
            text="Overlap",
        )
    ]
    remaining_segments = [
        TranscriptSegment(
            id=i + 2,
            post_id=1,
            sequence_num=i + 1,
            start_time=float(i + 1),
            end_time=float(i + 2),
            text=f"Segment {i + 1}",
        )
        for i in range(3)
    ]

    system_prompt = "System"
    template = Template("{{ transcript }}")

    with patch.object(
        classifier,
        "_validate_token_limit",
        side_effect=[False, True],
    ) as mock_validator:
        chunk_segments, user_prompt, consumed, trimmed = (
            classifier._build_chunk_payload(
                overlap_segments=overlap_segments,
                remaining_segments=remaining_segments,
                total_segments=overlap_segments + remaining_segments,
                post=Post(id=1, title="Test"),
                system_prompt=system_prompt,
                user_prompt_template=template,
                max_new_segments=3,
            )
        )

    assert trimmed is True
    assert consumed == 2
    assert len(chunk_segments) >= consumed
    assert mock_validator.call_count == 2
    assert user_prompt


def _promo_test_segments() -> list[TranscriptSegment]:
    return [
        TranscriptSegment(
            id=seg_id,
            post_id=1,
            sequence_num=seg_id - 1,
            start_time=float((seg_id - 1) * 10),
            end_time=float(seg_id * 10),
            text=f"Segment {seg_id}",
        )
        for seg_id in (1, 2, 3)
    ]


def _inserted_rows(
    classifier: AdClassifier,
    predictions: list[AdSegmentPrediction],
    feed: SimpleNamespace | None,
    segments: list[TranscriptSegment],
) -> list[dict]:
    cast(MagicMock, classifier.db_session).get.return_value = SimpleNamespace(feed=feed)
    model_call = ModelCall(
        id=7,
        post_id=1,
        model_name=classifier.config.llm_model,
        prompt="prompt",
        first_segment_sequence_num=0,
        last_segment_sequence_num=len(segments) - 1,
    )
    with (
        patch("podcast_processor.ad_classifier.writer_client") as writer,
        patch.object(classifier, "_maybe_add_preroll_context", return_value=0),
        patch.object(classifier, "_segment_has_ad_identification", return_value=False),
    ):
        writer.action.return_value = SimpleNamespace(
            success=True, data={"inserted": len(predictions)}
        )
        classifier._create_identifications(
            prediction_list=AdSegmentPredictionList(ad_segments=predictions),
            current_chunk_db_segments=segments,
            model_call=model_call,
        )
    if not writer.action.called:
        return []
    return writer.action.call_args.args[1]["identifications"]


def _one_of_each_category() -> list[AdSegmentPrediction]:
    return [
        AdSegmentPrediction(segment_offset=0.0, confidence=0.95, category="sponsor"),
        AdSegmentPrediction(
            segment_offset=10.0, confidence=0.95, category="cross_promo"
        ),
        AdSegmentPrediction(
            segment_offset=20.0, confidence=0.95, category="self_promo"
        ),
    ]


def test_create_identifications_applies_global_promo_actions(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    classifier.config.self_promo_action = "keep"
    classifier.config.cross_promo_action = "cut"

    rows = _inserted_rows(
        classifier, _one_of_each_category(), None, _promo_test_segments()
    )

    assert [row["transcript_segment_id"] for row in rows] == [1, 2]


def test_create_identifications_feed_promo_override_wins(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    classifier.config.self_promo_action = "keep"
    classifier.config.cross_promo_action = "cut"
    feed = SimpleNamespace(self_promo_action="cut", cross_promo_action="keep")

    rows = _inserted_rows(
        classifier, _one_of_each_category(), feed, _promo_test_segments()
    )

    assert [row["transcript_segment_id"] for row in rows] == [1, 3]


def test_create_identifications_does_not_demote_by_excerpt_label(
    test_classifier_with_mocks: AdClassifier,
) -> None:
    classifier = test_classifier_with_mocks
    classifier.config.output.min_confidence = 0.8
    predictions = AdSegmentPredictionList.model_validate(
        {
            "ad_segments": [{"segment_offset": 0.0, "confidence": 0.98}],
            "content_type": "technical_discussion",
        }
    ).ad_segments

    rows = _inserted_rows(classifier, predictions, None, _promo_test_segments()[:1])

    assert rows[0]["confidence"] == 0.98


def test_generate_user_prompt_includes_feed_context_and_recent_sponsors(
    test_config: Config,
    app: Flask,
) -> None:
    with app.app_context():
        classifier = AdClassifier(config=test_config, db_session=db.session)
        feed = Feed(
            title="Example Show",
            description="<p>A show about <b>examples</b>.</p>",
            rss_url="https://example.com/feed.xml",
            ad_detection_hint="Hosts read Patreon credits at the end.",
        )
        db.session.add(feed)
        db.session.commit()

        earlier = []
        for index in range(2):
            post = Post(
                feed_id=feed.id,
                guid=f"earlier-{index}",
                title=f"Earlier {index}",
                download_url=f"https://example.com/{index}.mp3",
                processed_audio_path=f"/srv/{index}.mp3",
                release_date=datetime(2026, 1, index + 1, tzinfo=UTC),
            )
            db.session.add(post)
            earlier.append(post)
        current = Post(
            feed_id=feed.id,
            guid="current",
            title="Current Episode",
            description="<p>Sponsors:</p><p>Squarespace</p>",
            download_url="https://example.com/current.mp3",
            release_date=datetime(2026, 2, 1, tzinfo=UTC),
        )
        db.session.add(current)
        db.session.commit()

        for post in earlier:
            call = ModelCall(
                post_id=post.id,
                model_name="m",
                prompt="p",
                first_segment_sequence_num=0,
                last_segment_sequence_num=0,
                status="success",
            )
            segment = TranscriptSegment(
                post_id=post.id,
                sequence_num=0,
                start_time=0.0,
                end_time=5.0,
                text="Try Squarespace today at squarespace.com/example.",
            )
            db.session.add_all([call, segment])
            db.session.commit()
            db.session.add(
                Identification(
                    transcript_segment_id=segment.id,
                    model_call_id=call.id,
                    confidence=0.95,
                    label="ad",
                )
            )
        db.session.commit()

        user_prompt = classifier._generate_user_prompt(
            current_chunk_db_segments=[],
            post=current,
            user_prompt_template=Template(
                "{{ feed_title }}|{{ feed_description }}|{{ episode_title }}|"
                "{{ episode_notes }}|{{ known_sponsors }}|{{ feed_hint }}"
            ),
            includes_start=False,
            includes_end=False,
        )

    assert user_prompt == (
        "Example Show|A show about examples .|Current Episode|"
        "Sponsors | Squarespace|Squarespace|Hosts read Patreon credits at the end."
    )
