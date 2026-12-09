import logging
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from app.extensions import db
from app.models import Feed, Identification, Post, TranscriptSegment
from podcast_processor.ad_merger import AdMerger
from podcast_processor.audio_processor import AudioProcessor
from shared.config import Config
from shared.test_utils import create_standard_test_config


@pytest.fixture
def test_processor(
    test_config: Config,
    test_logger: logging.Logger,
) -> AudioProcessor:
    """Return an AudioProcessor instance with default dependencies for testing."""
    return AudioProcessor(config=test_config, logger=test_logger)


@pytest.fixture
def test_processor_with_mocks(
    test_config: Config,
    test_logger: logging.Logger,
    mock_db_session: MagicMock,
) -> AudioProcessor:
    """Return an AudioProcessor instance with mock dependencies for testing."""
    mock_identification_query = MagicMock()
    mock_transcript_segment_query = MagicMock()
    mock_model_call_query = MagicMock()

    return AudioProcessor(
        config=test_config,
        logger=test_logger,
        identification_query=mock_identification_query,
        transcript_segment_query=mock_transcript_segment_query,
        model_call_query=mock_model_call_query,
        db_session=mock_db_session,
    )


def test_get_ad_segments(app: Flask) -> None:
    """Test retrieving ad segments from the database"""
    # Create test data
    post = Post(id=1, title="Test Post")
    segment = TranscriptSegment(
        id=1,
        post_id=1,
        sequence_num=0,
        start_time=0.0,
        end_time=10.0,
        text="Test segment",
    )
    identification = Identification(
        transcript_segment_id=1, model_call_id=1, label="ad", confidence=0.9
    )

    with app.app_context():
        # Create mocks
        mock_identification_query = MagicMock()
        mock_query_chain = MagicMock()
        mock_identification_query.join.return_value = mock_query_chain
        mock_query_chain.join.return_value = mock_query_chain
        mock_query_chain.filter.return_value = mock_query_chain
        mock_query_chain.all.return_value = [identification]

        # Create processor with mocks
        test_processor = AudioProcessor(
            config=create_standard_test_config(),
            identification_query=mock_identification_query,
        )

        with patch.object(identification, "transcript_segment", segment):
            segments = test_processor.get_ad_segments(post)

            assert len(segments) == 1
            assert segments[0] == (0.0, 10.0)


def _merged_window_after_refinement(
    processor: AudioProcessor,
    ad_windows: list[tuple[float, float]],
    refined: list[tuple[float, float, float, float]],
) -> tuple[float, float]:
    """Merge real segments like get_ad_segments() and apply persisted refinement.

    `refined` holds (orig_start, orig_end, refined_start, refined_end) tuples.
    """
    segments = [
        TranscriptSegment(
            id=n, post_id=1, sequence_num=n, start_time=a, end_time=b, text="ad"
        )
        for n, (a, b) in enumerate(ad_windows, start=1)
    ]
    identifications = [
        Identification(transcript_segment_id=seg.id, label="ad", confidence=0.95)
        for seg in segments
    ]
    groups = AdMerger().merge(segments, identifications, max_gap=60.0)
    assert len(groups) == 1

    post_row = MagicMock()
    post_row.refined_ad_boundaries = [
        {
            "orig_start": o_start,
            "orig_end": o_end,
            "refined_start": r_start,
            "refined_end": r_end,
        }
        for o_start, o_end, r_start, r_end in refined
    ]
    with patch.object(processor, "_safe_get_post_row", return_value=post_row):
        processor._apply_refined_boundaries(Post(id=1, title="Test Post"), groups)
    return groups[0].start_time, groups[0].end_time


@pytest.mark.parametrize(
    ("ad_windows", "refined", "expected"),
    [
        pytest.param(
            # Issue #307: second ad block is too short to be refined.
            [(0.5, 10.0), (10.0, 20.0), (20.0, 31.9), (58.1, 60.4)],
            [(0.5, 31.9, 0.5, 31.9)],
            (0.5, 60.4),
            id="unrefined-tail-is-kept",
        ),
        pytest.param(
            [(0.5, 10.0), (50.0, 60.0), (70.0, 90.0)],
            [(70.0, 90.0, 70.0, 90.0)],
            (0.5, 90.0),
            id="unrefined-head-is-kept",
        ),
        pytest.param(
            # Content segments touching the ad (20-60) were kept by refinement.
            [(0.0, 20.0), (20.0, 40.0), (40.0, 60.0), (60.0, 70.0)],
            [(20.0, 60.0, 20.0, 60.0)],
            (20.0, 60.0),
            id="refined-equals-original-trims-touching-content",
        ),
        pytest.param(
            # Refinement extended the start back to 12s.
            [(0.0, 20.0), (20.0, 40.0), (40.0, 60.0)],
            [(20.0, 60.0, 12.0, 57.4)],
            (12.0, 57.4),
            id="extended-start-trims-to-refined-start",
        ),
        pytest.param(
            [(10.0, 30.0), (30.0, 50.0), (50.0, 60.0)],
            [(10.0, 60.0, 12.5, 57.0)],
            (12.5, 57.0),
            id="single-block-narrowed-on-both-edges",
        ),
    ],
)
def test_apply_refined_boundaries_on_merged_group(
    test_processor_with_mocks: AudioProcessor,
    ad_windows: list[tuple[float, float]],
    refined: list[tuple[float, float, float, float]],
    expected: tuple[float, float],
) -> None:
    """Refined limits clamp only the group edges that a refined block covers."""
    assert (
        _merged_window_after_refinement(test_processor_with_mocks, ad_windows, refined)
        == expected
    )


def test_merge_ad_segments(
    test_processor_with_mocks: AudioProcessor,
) -> None:
    """Test merging of nearby ad segments"""
    duration_ms = 30000  # 30 seconds
    ad_segments = [
        (0.0, 5.0),  # 0-5s
        (6.0, 10.0),  # 6-10s - should merge with first segment
        (20.0, 25.0),  # 20-25s - should stay separate
    ]

    merged = test_processor_with_mocks.merge_ad_segments(
        duration_ms=duration_ms,
        ad_segments=ad_segments,
        min_ad_segment_length_seconds=2.0,
        min_ad_segment_separation_seconds=2.0,
    )

    # Should merge first two segments
    assert len(merged) == 2
    assert merged[0] == (0, 10000)  # 0-10s
    assert merged[1] == (20000, 25000)  # 20-25s


def test_merge_ad_segments_with_short_segments(
    test_processor_with_mocks: AudioProcessor,
) -> None:
    """Test that segments shorter than minimum length are filtered out"""
    duration_ms = 30000
    ad_segments = [
        (0.0, 1.0),  # Too short, should be filtered
        (10.0, 15.0),  # Long enough, should stay
        (20.0, 20.5),  # Too short, should be filtered
    ]

    merged = test_processor_with_mocks.merge_ad_segments(
        duration_ms=duration_ms,
        ad_segments=ad_segments,
        min_ad_segment_length_seconds=2.0,
        min_ad_segment_separation_seconds=2.0,
    )

    assert len(merged) == 1
    assert merged[0] == (10000, 15000)


def test_merge_ad_segments_end_extension(
    test_processor_with_mocks: AudioProcessor,
) -> None:
    """Test that segments near the end are extended to the end"""
    duration_ms = 30000
    ad_segments = [
        (28.0, 29.0),  # Near end, should extend to 30s
    ]

    merged = test_processor_with_mocks.merge_ad_segments(
        duration_ms=duration_ms,
        ad_segments=ad_segments,
        min_ad_segment_length_seconds=2.0,
        min_ad_segment_separation_seconds=2.0,
    )

    assert len(merged) == 1
    assert merged[0] == (28000, 30000)  # Extended to end


def test_process_audio(
    app: Flask,
    test_config: Config,
    test_logger: logging.Logger,
) -> None:
    """Test the process_audio method"""
    with app.app_context():
        processor = AudioProcessor(
            config=test_config, logger=test_logger, db_session=db.session
        )

        feed = Feed(title="Test Feed", rss_url="http://example.com/rss.xml")
        db.session.add(feed)
        db.session.commit()

        post = Post(
            feed_id=feed.id,
            title="Test Post",
            guid="test-audio-guid",
            download_url="http://example.com/audio.mp3",
            unprocessed_audio_path="path/to/audio.mp3",
        )
        db.session.add(post)
        db.session.commit()

        output_path = "path/to/output.mp3"

        # Set up mocks for get_ad_segments and get_audio_duration_ms
        with (
            patch.object(processor, "get_ad_segments", return_value=[(5.0, 10.0)]),
            patch(
                "podcast_processor.audio_processor.get_audio_duration_ms",
                side_effect=[30000, 24000],
            ),
            patch(
                "podcast_processor.audio_processor.clip_segments_with_fade"
            ) as mock_clip,
        ):
            # Call the method
            removed_segments = processor.process_audio(post, output_path)

            refreshed = db.session.get(Post, post.id)
            assert refreshed is not None
            assert refreshed.duration == 24.0  # processed output duration
            assert refreshed.processed_audio_path == output_path
            # The default test config extends a final ad segment to the end when
            # it is within the minimum separation threshold of the episode end.
            assert removed_segments == [(5000, 30000)]
            mock_clip.assert_called_once()
