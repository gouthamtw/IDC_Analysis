"""
Thin LLM adapter for IDC Pulse — mirrors URVE Pulse.

Backend: Gemini 2.5 on Vertex AI (in-GCP, no third party). The rest of the app only
calls generate_text / generate_json, so swapping models later is a one-file change.
"""
from __future__ import annotations

import json
import os
import functools

from google import genai
from google.genai import types

PROJECT = os.environ.get("IDC_GCP_PROJECT", "tw-dp-operational-excellence")
LOCATION = os.environ.get("IDC_VERTEX_LOCATION", "us-central1")
MODEL = os.environ.get("IDC_MODEL", "gemini-2.5-pro")              # narrative quality
FAST_MODEL = os.environ.get("IDC_FAST_MODEL", "gemini-2.5-flash")  # cheap/fast


@functools.lru_cache(maxsize=1)
def _client() -> genai.Client:
    return genai.Client(vertexai=True, project=PROJECT, location=LOCATION)


def _thinking(thinking_budget):
    return (types.ThinkingConfig(thinking_budget=thinking_budget)
            if thinking_budget is not None else None)


def generate_text(prompt: str, system: str | None = None,
                  model: str | None = None, temperature: float = 0.2,
                  thinking_budget: int | None = None) -> str:
    cfg = types.GenerateContentConfig(system_instruction=system,
                                      temperature=temperature,
                                      thinking_config=_thinking(thinking_budget))
    r = _client().models.generate_content(
        model=model or MODEL, contents=prompt, config=cfg)
    return (r.text or "").strip()


def generate_json(prompt: str, system: str | None = None,
                  model: str | None = None, temperature: float = 0.2,
                  schema: dict | None = None,
                  thinking_budget: int | None = None) -> dict | list:
    """Return parsed JSON via Gemini JSON mode. Retries once on a malformed payload."""
    cfg = types.GenerateContentConfig(
        system_instruction=system,
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=_thinking(thinking_budget),
    )
    last_err = None
    for _ in range(2):
        r = _client().models.generate_content(
            model=model or MODEL, contents=prompt, config=cfg)
        parsed = _loads_lenient((r.text or "").strip())
        if parsed is not None:
            return parsed
        last_err = (r.text or "")[:200]
    raise ValueError(f"generate_json: could not parse model output after retry: {last_err!r}")


def _loads_lenient(text: str):
    """Best-effort JSON parse: raw -> strip ```fences -> extract outermost {...}/[...]."""
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t[:4].lower() == "json":
            t = t[4:]
        t = t.strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    for op, cl in (("{", "}"), ("[", "]")):
        i, j = t.find(op), t.rfind(cl)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except json.JSONDecodeError:
                continue
    return None


if __name__ == "__main__":
    print("text:", generate_text("In 6 words, what is indirect-cost intelligence?"))
