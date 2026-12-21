import asyncio
import wave
from pathlib import Path

import pytest

from app.error_handlers import AppError, ErrorType
from app.validators import audio


def test_validate_file_extension_accepts_wav() -> None:
    """Positive case: .wav extension (case-insensitive) is accepted."""

    audio.validate_file_extension("song.WAV")
    audio.validate_file_extension("subdir/sample.wav")


def test_validate_content_type_accepts_allowed_types() -> None:
    """Allowed MIME types should not raise an error."""

    class FakeFile:
        def __init__(self, content_type: str) -> None:
            self.content_type = content_type

    for ct in audio.ALLOWED_CONTENT_TYPES:
        audio.validate_content_type(FakeFile(ct))


def test_validate_file_size_accepts_exact_limit() -> None:
    """Exactly `MAX_FILE_SIZE` bytes should be accepted."""

    chunk = b"x" * 65536
    chunks = [chunk] * (audio.MAX_FILE_SIZE // 65536)

    class FakeUpload:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        async def read(self, n: int) -> bytes:  # noqa: ARG002
            if not self._chunks:
                return b""
            return self._chunks.pop(0)

    content = asyncio.run(audio.validate_file_size(FakeUpload(chunks)))
    assert len(content) == audio.MAX_FILE_SIZE


def test_validate_file_size_many_small_chunks_accept() -> None:
    """Many small chunks that sum to the limit should be accepted."""

    chunk_size = 8192
    num_chunks = audio.MAX_FILE_SIZE // chunk_size
    chunks = [b"x" * chunk_size] * num_chunks

    class FakeUploadMany:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        async def read(self, n: int) -> bytes:  # noqa: ARG002
            if not self._chunks:
                return b""
            return self._chunks.pop(0)

    content = asyncio.run(audio.validate_file_size(FakeUploadMany(chunks)))
    assert len(content) == audio.MAX_FILE_SIZE


def _write_wav(path: Path, n_frames: int, sample_rate: int = 16000) -> None:
    """Write a real mono 16-bit WAV with the given number of frames."""

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)


def test_validate_audio_duration_accepts_exact_limit(tmp_path: Path) -> None:
    """Duration exactly equal to the limit is accepted (no exception)."""

    p = tmp_path / "sample.wav"
    _write_wav(p, audio.MAX_AUDIO_DURATION * 16000)

    # should not raise
    audio.validate_audio_duration(p)


def test_validate_audio_duration_rejects_over(tmp_path: Path) -> None:
    """Duration exceeding the limit by one sample should be rejected."""

    p = tmp_path / "sample.wav"
    _write_wav(p, audio.MAX_AUDIO_DURATION * 16000 + 1)

    with pytest.raises(AppError) as err:
        audio.validate_audio_duration(p)

    assert err.value.status_code == 413


def test_validate_wav_structure_accepts_minimal_wav(tmp_path: Path) -> None:
    """Create a small valid WAV and ensure the structure validator accepts it."""

    p = tmp_path / "good.wav"

    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00" * 8000 * 2)

    # should not raise
    audio.validate_wav_structure(p)


def test_validate_content_type_rejects_unsupported() -> None:
    class FakeFile:
        content_type = "text/plain"

    with pytest.raises(AppError) as err:
        audio.validate_content_type(FakeFile())

    assert err.value.status_code == 415
    assert err.value.error_type == ErrorType.UNSUPPORTED_MEDIA_TYPE
    assert "Unsupported media type" in err.value.message


def test_validate_file_extension_rejects_non_wav() -> None:
    with pytest.raises(AppError) as err:
        audio.validate_file_extension("song.mp3")

    assert err.value.status_code == 400
    assert err.value.error_type == ErrorType.BAD_REQUEST
    assert err.value.message == "Filename must have a .wav extension."


def test_validate_file_size_empty() -> None:
    class FakeUpload:
        async def read(self, n: int) -> bytes:  # noqa: ARG002
            return b""

    with pytest.raises(AppError) as err:
        asyncio.run(audio.validate_file_size(FakeUpload()))

    assert err.value.status_code == 400
    assert err.value.error_type == ErrorType.BAD_REQUEST
    assert "Uploaded file is empty." in err.value.message


def test_validate_file_size_exceeds() -> None:
    half = audio.MAX_FILE_SIZE // 2 + 1

    class FakeUpload:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        async def read(self, n: int) -> bytes:  # noqa: ARG002
            if not self._chunks:
                return b""
            return self._chunks.pop(0)

    fa = FakeUpload([b"x" * half, b"x" * half])

    with pytest.raises(AppError) as err:
        asyncio.run(audio.validate_file_size(fa))

    assert err.value.status_code == 413
    assert err.value.error_type == ErrorType.FILE_TOO_LARGE


def test_validate_wav_headers_too_small() -> None:
    with pytest.raises(AppError) as err:
        audio.validate_wav_headers(b"short")

    assert err.value.status_code == 400
    assert err.value.message == "File too small to be a valid WAV."


def test_validate_wav_headers_invalid_magic() -> None:
    with pytest.raises(AppError) as err:
        audio.validate_wav_headers(b"X" * 12)

    assert err.value.status_code == 400
    assert err.value.message == "File does not have valid WAV headers."


def test_validate_wav_structure_raises_on_corrupt_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not a wav")

    with pytest.raises(AppError) as err:
        audio.validate_wav_structure(bad)

    assert err.value.status_code == 400


def test_validate_audio_duration_metadata_error(tmp_path: Path) -> None:
    """A file that is not parseable WAV audio maps to a 400 metadata error."""

    p = tmp_path / "sample.wav"
    p.write_bytes(b"RIFF" + b"\x00" * 64 + b"WAVE")

    with pytest.raises(AppError) as err:
        audio.validate_audio_duration(p)

    assert err.value.status_code == 400


def test_validate_audio_duration_exceeds(tmp_path: Path) -> None:
    """A recording a full second over the limit is rejected with 413."""

    p = tmp_path / "sample.wav"
    _write_wav(p, (audio.MAX_AUDIO_DURATION + 1) * 16000)

    with pytest.raises(AppError) as err:
        audio.validate_audio_duration(p)

    assert err.value.status_code == 413


def test_validate_audio_duration_accepts_exact_minimum(tmp_path: Path) -> None:
    """Duration exactly equal to the minimum is accepted."""

    p = tmp_path / "sample.wav"
    _write_wav(p, audio.MIN_AUDIO_DURATION * 16000)

    # should not raise
    audio.validate_audio_duration(p)


def test_validate_audio_duration_rejects_under_minimum(tmp_path: Path) -> None:
    """One sample short of the minimum is AUDIO_TOO_SHORT, with the measured values."""

    p = tmp_path / "sample.wav"
    _write_wav(p, audio.MIN_AUDIO_DURATION * 16000 - 1)

    with pytest.raises(AppError) as err:
        audio.validate_audio_duration(p)

    assert err.value.status_code == 400
    assert err.value.error_type == ErrorType.AUDIO_TOO_SHORT
    assert err.value.extra == {
        "duration_seconds": round((audio.MIN_AUDIO_DURATION * 16000 - 1) / 16000, 2),
        "min_duration_seconds": audio.MIN_AUDIO_DURATION,
    }


def test_validate_audio_duration_rejects_empty_audio(tmp_path: Path) -> None:
    """A header-only WAV with zero frames is too short, not a crash."""

    p = tmp_path / "sample.wav"
    _write_wav(p, 0)

    with pytest.raises(AppError) as err:
        audio.validate_audio_duration(p)

    assert err.value.error_type == ErrorType.AUDIO_TOO_SHORT


def test_validate_audio_contents_rejects_silence(tmp_path: Path) -> None:
    """An all-zero recording is rejected as silent."""

    p = tmp_path / "sample.wav"
    _write_wav(p, 5 * 16000)

    with pytest.raises(AppError) as err:
        audio.validate_audio_contents(p)

    assert err.value.status_code == 400
    assert err.value.error_type == ErrorType.BAD_REQUEST
    assert err.value.message == "Audio file is silent."


def test_validate_audio_contents_accepts_single_nonzero_sample(tmp_path: Path) -> None:
    """One non-zero sample anywhere is enough to count as not silent."""

    p = tmp_path / "sample.wav"
    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 16000 + b"\x01\x00" + b"\x00\x00" * 16000)

    # should not raise
    audio.validate_audio_contents(p)


def test_validate_audio_contents_raises_on_corrupt_file(tmp_path: Path) -> None:
    """Unparseable audio maps to a 400 read error, not a 500."""

    p = tmp_path / "bad.wav"
    p.write_bytes(b"not a wav")

    with pytest.raises(AppError) as err:
        audio.validate_audio_contents(p)

    assert err.value.status_code == 400
    assert err.value.message == "Could not read audio data."


def _write_8bit_wav(path: Path, frames: bytes) -> None:
    """Write a mono 8-bit (unsigned) WAV with the given raw frames."""

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(1)
        wf.setframerate(16000)
        wf.writeframes(frames)


def test_validate_audio_contents_rejects_8bit_silence(tmp_path: Path) -> None:
    """8-bit WAV is unsigned, so silence is 0x80 rather than 0x00."""

    p = tmp_path / "sample.wav"
    _write_8bit_wav(p, b"\x80" * 5 * 16000)

    with pytest.raises(AppError) as err:
        audio.validate_audio_contents(p)

    assert err.value.message == "Audio file is silent."


def test_validate_audio_contents_accepts_8bit_zero_bytes(tmp_path: Path) -> None:
    """In 8-bit WAV, 0x00 is full negative amplitude, not silence."""

    p = tmp_path / "sample.wav"
    _write_8bit_wav(p, b"\x00" * 5 * 16000)

    # should not raise
    audio.validate_audio_contents(p)


@pytest.mark.parametrize("validate", [
    audio.validate_wav_structure,
    audio.validate_audio_duration,
    audio.validate_audio_contents,
])
def test_validators_reject_a_wav_cut_off_mid_header(tmp_path: Path, validate) -> None:
    """`wave` raises EOFError here, not wave.Error."""

    path = tmp_path / "truncated.wav"
    path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00")

    with pytest.raises(AppError) as excinfo:
        validate(path)

    assert excinfo.value.status_code == 400
    assert excinfo.value.error_type == ErrorType.BAD_REQUEST
