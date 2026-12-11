import logging
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from openai.types.audio.transcription_segment import TranscriptionSegment

# from pytest_mock import MockerFixture


@pytest.mark.skip
def test_remote_transcribe() -> None:
    # import here instead of the toplevel because torch is not installed properly in CI.
    from podcast_processor.transcribe import (
        OpenAIWhisperTranscriber,
    )

    logger = logging.getLogger("global_logger")
    from shared.test_utils import create_standard_test_config

    config = create_standard_test_config().model_dump()

    transcriber = OpenAIWhisperTranscriber(logger, config)

    transcription = transcriber.transcribe("file.mp3", language="en")
    assert transcription == []


@pytest.mark.skip
def test_local_transcribe() -> None:
    # import here instead of the toplevel because torch is not installed properly in CI.
    from podcast_processor.transcribe import (
        LocalWhisperTranscriber,
    )

    logger = logging.getLogger("global_logger")
    transcriber = LocalWhisperTranscriber(logger, "base.en")
    transcription = transcriber.transcribe("src/tests/file.mp3", language="en")
    assert transcription == []


@pytest.mark.skip
def test_groq_transcribe(mocker: Any) -> None:
    # import here instead of the toplevel because dependencies aren't installed properly in CI.
    from podcast_processor.transcribe import (
        GroqWhisperTranscriber,
    )
    from shared.config import (
        GroqWhisperConfig,
    )

    # Mock the requests call
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "segments": [
            {"start": 0.0, "end": 1.0, "text": "This is a test segment."},
            {"start": 1.0, "end": 2.0, "text": "This is another test segment."},
        ]
    }
    mocker.patch("requests.post", return_value=mock_response)

    # Mock file operations
    mocker.patch("builtins.open", mocker.mock_open(read_data="test audio data"))
    mocker.patch("pathlib.Path.exists", return_value=True)
    mocker.patch("podcast_processor.audio.split_audio", return_value=[("test.mp3", 0)])
    mocker.patch("shutil.rmtree")

    logger = logging.getLogger("global_logger")
    config = GroqWhisperConfig(
        api_key="test_key", model="whisper-large-v3-turbo", language="en"
    )

    transcriber = GroqWhisperTranscriber(logger, config)
    transcription = transcriber.transcribe("test.mp3", language="en")

    assert len(transcription) == 2
    assert transcription[0].text == "This is a test segment."
    assert transcription[1].text == "This is another test segment."


def test_offset() -> None:
    # import here instead of the toplevel because torch is not installed properly in CI.
    from podcast_processor.transcribe import (
        OpenAIWhisperTranscriber,
    )

    assert OpenAIWhisperTranscriber.add_offset_to_segments(
        [
            TranscriptionSegment(
                id=1,
                avg_logprob=2,
                seek=6,
                temperature=7,
                text="hi",
                tokens=[],
                compression_ratio=3,
                no_speech_prob=4,
                start=12.345,
                end=45.678,
            )
        ],
        123,
    ) == [
        TranscriptionSegment(
            id=1,
            avg_logprob=2,
            seek=6,
            temperature=7,
            text="hi",
            tokens=[],
            compression_ratio=3,
            no_speech_prob=4,
            start=12.468,
            end=45.800999999999995,
        )
    ]


@pytest.mark.parametrize("provider", ["remote", "groq"])
@pytest.mark.parametrize("language", ["", "en", "es"])
def test_remote_language_is_optional_on_the_wire(
    tmp_path: Any, provider: str, language: str
) -> None:
    from groq import Groq
    from openai import OpenAI

    from podcast_processor.transcribe import (
        GroqWhisperTranscriber,
        OpenAIWhisperTranscriber,
    )
    from shared.config import GroqWhisperConfig, RemoteWhisperConfig

    sent: list[bytes] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request.read())
        return httpx.Response(200, json={"text": "", "segments": []})

    sdk = OpenAI if provider == "remote" else Groq
    client = sdk(
        api_key="test-only",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    with patch(f"podcast_processor.transcribe.{sdk.__name__}", return_value=client):
        if provider == "remote":
            transcriber: Any = OpenAIWhisperTranscriber(
                logging.getLogger(__name__),
                RemoteWhisperConfig(api_key="test-only", language=language),
            )
        else:
            transcriber = GroqWhisperTranscriber(
                logging.getLogger(__name__),
                GroqWhisperConfig(api_key="test-only", language=language),
            )
    chunk = tmp_path / "chunk.mp3"
    chunk.write_bytes(b"fake audio; no real provider is used")
    try:
        transcriber.get_segments_for_chunk(str(chunk), language=language)
        assert len(sent) == 1
        if language:
            assert b'name="language"' in sent[0]
            assert f"\r\n\r\n{language}\r\n".encode() in sent[0]
        else:
            assert b'name="language"' not in sent[0]
    finally:
        client.close()


def test_feed_language_overrides_auto_detect_global_default(
    app: Any, test_config: Any
) -> None:
    from podcast_processor.transcribe import Transcriber
    from podcast_processor.transcription_manager import TranscriptionManager
    from shared.config import RemoteWhisperConfig

    test_config.whisper = RemoteWhisperConfig(api_key="test-only", language="")
    manager = TranscriptionManager(
        logging.getLogger(__name__),
        test_config,
        transcriber=MagicMock(spec=Transcriber),
    )
    assert manager._effective_language(None) == ""
    assert manager._effective_language("zh") == "zh"
