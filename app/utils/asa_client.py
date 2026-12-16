"""HTTP client for the inference container.

Started as a copy of inference/dta_scorer/client.py but has diverged: do not overwrite it.

Scores are CEFR values on a 0-6 scale, and only `proficiency` is calibrated.
"""
from typing import Any

import httpx

# Scoring takes 2-8 s and is serialised on the GPU. Leaves room for a few queued requests.
DEFAULT_TIMEOUT = 60.0


class ASAError(RuntimeError):
    """Inference service failed. `.status` is the HTTP code, or None if unreachable.

    `.timed_out` means the scorer is alive but busy, so retrying later can help. A failed
    connection also has status None, but leaves it False.
    """

    def __init__(self, message: str, status: int | None = None, detail: str | None = None,
                 timed_out: bool = False):
        super().__init__(message)
        self.status = status
        self.detail = detail
        self.timed_out = timed_out


class ASAClient:
    """Async client for the inference container's /score and /health endpoints."""

    def __init__(self, base_url: str = "http://inference:8000",
                 timeout: float = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def health(self) -> dict[str, Any]:
        """Readiness. Returns 503 while the model loads (~20 s), so treat that as 'not yet'."""
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get(f"{self.base_url}/health")
            if r.status_code != 200:
                raise ASAError(f"inference not ready ({r.status_code})", r.status_code)
            payload: dict[str, Any] = r.json()
            return payload

    async def assess(self, audio: bytes, task_id: int, filename: str = "audio.wav",
                     transcript: str | None = None) -> dict[str, Any]:
        """Score one recording.

        audio:      WAV bytes, ideally 16 kHz mono.
        task_id:    dta-server's integer task id. An unmapped id returns 404.
        transcript: Bypasses ASR. Debugging only: the model was trained on ASR text.
        """
        files = {"audio": (filename or "audio.wav", audio, "audio/wav")}
        data = {"task_id": str(task_id)}
        if transcript is not None:
            data["transcript"] = transcript

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                r = await c.post(f"{self.base_url}/score", files=files, data=data)
        except httpx.TimeoutException as e:
            raise ASAError(
                f"inference service timed out after {self.timeout}s (busy or wedged): {e}",
                timed_out=True) from e
        except httpx.RequestError as e:
            raise ASAError(f"inference service unreachable at {self.base_url}: {e}") from e

        if r.status_code != 200:
            detail = _detail(r)
            raise ASAError(f"scoring failed ({r.status_code}): {detail}",
                           r.status_code, detail)

        return to_server_shape(r.json())


def to_server_shape(payload: dict[str, Any]) -> dict[str, Any]:
    """Inference response -> dta-server's field names.

    Kept as a free function so it can be unit-tested against a recorded payload without a
    running service.
    """
    dims = payload["dimensions"]
    cefr = payload["cefr"]
    return {
        "transcript": payload["transcript"],
        "scores": {
            # calibrated
            "proficiency": cefr["score"],
            # raw model outputs, not calibrated
            "fluency": dims["fluency"]["score"],
            "pronunciation": dims["pronunciation"]["score"],
            "range": dims["range"]["score"],
            "accuracy": dims["accuracy"]["score"],
        },
        # Research banding, replaced by app/utils/cefr.py in production.
        "cefr_label": cefr["label"],
        "cefr_label_fine": cefr["label_fine"],
        "dimension_labels": {
            d: {"label": dims[d]["label"], "label_fine": dims[d]["label_fine"]}
            for d in ("fluency", "pronunciation", "range", "accuracy")
        },
        # True when the score is a boundary of the calibrated range, not a measurement.
        "clipped": cefr["clipped_to_calibration_range"],
        # None when the relevance check did not run, which does not mean "off topic".
        "content": payload.get("content"),
        "reportable_range": cefr["reportable_range"],
        "proficiency_uncalibrated": cefr["score_uncalibrated"],
        "task": payload["task"],
        "audio": payload["audio"],               # duration_sec, truncated (>120 s is cut)
        "model_checkpoint": payload["model"]["checkpoint"],
    }


def _detail(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail", r.text))[:500]
    except Exception:  # pylint: disable=broad-exception-caught  # any non-JSON body
        return r.text[:500]
