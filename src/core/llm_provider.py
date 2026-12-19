import abc
import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)


def is_local_url(url: str) -> bool:
    """Prüft, ob eine Server-URL ausschließlich auf den lokalen Rechner zeigt."""
    try:
        parsed = urlparse((url or "").strip())
        host = (parsed.hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "::1")
    except Exception:
        return False


def _compute_effective_num_ctx(system_prompt: str, user_prompt: str, max_ctx: int) -> int:
    """Skaliert num_ctx passend zur Prompt-Größe, um RAM auf Laptops zu sparen."""
    est_tokens = int((len(system_prompt) + len(user_prompt)) / 3.2) + 1536
    for bucket in (2048, 4096, 6144, 8192, 16384):
        if est_tokens <= bucket:
            return min(max_ctx, bucket)
    return max_ctx


class LLMProviderError(RuntimeError):
    """Benutzerfreundlicher Fehler bei Kommunikation mit dem lokalen LLM-Server."""


class LLMProvider(abc.ABC):
    """Austauschbare Schnittstelle für lokale/private LLM-Backends."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    @property
    @abc.abstractmethod
    def default_model(self) -> str:
        raise NotImplementedError

    @abc.abstractmethod
    async def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict,
        model: Optional[str] = None,
        temperature: float = 0.1,
    ) -> Any:
        raise NotImplementedError

    @abc.abstractmethod
    def list_models(self) -> List[str]:
        raise NotImplementedError

    @abc.abstractmethod
    def check_health(self, required_model: Optional[str] = None) -> Tuple[bool, str]:
        raise NotImplementedError


def _parse_json_content(raw_text: str) -> Any:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text.strip())


class OllamaProvider(LLMProvider):
    """100 % lokaler LLM-Provider auf Basis von Ollama (/api/chat & /api/tags)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "gemma4:26b",
        think: bool = False,
        timeout_sec: int = 180,
        num_ctx: int = 8192,
        keep_alive: str = "10m",
        max_retries: int = 2,
    ):
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self._model = (model or "gemma4:26b").strip()
        self.think = bool(think)
        self.timeout_sec = max(10, int(timeout_sec))
        self.num_ctx = max(1024, int(num_ctx))
        self.keep_alive = str(keep_alive if keep_alive is not None else "10m")
        self.max_retries = max(1, int(max_retries))
        self._shared_client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self):
        timeout = httpx.Timeout(timeout=float(self.timeout_sec), connect=10.0)
        self._shared_client = httpx.AsyncClient(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._shared_client is not None:
            await self._shared_client.aclose()
            self._shared_client = None
        return False

    @property
    def default_model(self) -> str:
        return self._model

    async def _post_chat(self, url: str, payload: Dict[str, Any], timeout: httpx.Timeout) -> httpx.Response:
        if self._shared_client is not None:
            return await self._shared_client.post(url, json=payload)
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, json=payload)

    async def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict,
        model: Optional[str] = None,
        temperature: float = 0.1,
    ) -> Any:
        target_model = (model or self._model).strip()
        effective_ctx = _compute_effective_num_ctx(system_prompt, user_prompt, self.num_ctx)
        payload: Dict[str, Any] = {
            "model": target_model,
            "stream": False,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "format": json_schema,
            "options": {
                "temperature": temperature,
                "num_ctx": effective_ctx,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        url = f"{self.base_url}/api/chat"
        timeout = httpx.Timeout(timeout=float(self.timeout_sec), connect=10.0)
        last_error: Optional[Exception] = None

        for attempt in range(self.max_retries):
            try:
                response = await self._post_chat(url, payload, timeout)

                if response.status_code == 404:
                    raise LLMProviderError(
                        f"Ollama-Modell '{target_model}' ist nicht installiert. "
                        f"Führe im Terminal aus: ollama pull {target_model}"
                    )
                if response.status_code >= 400:
                    detail = response.text[:300]
                    raise LLMProviderError(f"Ollama-Fehler HTTP {response.status_code}: {detail}")

                data = response.json()
                message = data.get("message") or {}
                raw_content = message.get("content", "")
                if not raw_content:
                    raise LLMProviderError("Ollama hat eine leere Antwort zurückgegeben.")
                return _parse_json_content(raw_content)

            except LLMProviderError:
                raise
            except httpx.ConnectError as e:
                raise LLMProviderError(
                    f"Ollama ist unter {self.base_url} nicht erreichbar. "
                    "Bitte starte Ollama (https://ollama.com) und prüfe die Server-URL in den Einstellungen."
                ) from e
            except httpx.ReadTimeout as e:
                last_error = e
                logger.warning(
                    "Ollama-Timeout bei Modell '%s' (Versuch %d/%d).",
                    target_model,
                    attempt + 1,
                    self.max_retries,
                )
                if attempt + 1 >= self.max_retries:
                    raise LLMProviderError(
                        f"Ollama-Timeout nach {self.timeout_sec}s (Modell '{target_model}'). "
                        "Versuche eine kleinere Batch-Größe oder ein schnelleres Modell (z. B. qwen3.5:9b)."
                    ) from e
                await asyncio.sleep(1.5)
            except json.JSONDecodeError as e:
                last_error = e
                logger.warning("Ungültiges JSON von Ollama (Versuch %d/%d): %s", attempt + 1, self.max_retries, e)
                if attempt + 1 >= self.max_retries:
                    raise LLMProviderError(f"Ollama lieferte kein gültiges JSON: {e}") from e
                await asyncio.sleep(1.0)
            except Exception as e:
                last_error = e
                if attempt + 1 >= self.max_retries:
                    raise LLMProviderError(f"Unerwarteter Ollama-Fehler: {e}") from e
                await asyncio.sleep(1.0)

        raise LLMProviderError(f"Ollama-Anfrage fehlgeschlagen: {last_error}")

    def list_models(self) -> List[str]:
        url = f"{self.base_url}/api/tags"
        timeout = httpx.Timeout(timeout=10.0, connect=5.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(url)
            response.raise_for_status()
            data = response.json()
            models = [m.get("name", "").strip() for m in data.get("models", []) if m.get("name")]
            return sorted(set(models))
        except httpx.ConnectError as e:
            raise LLMProviderError(
                f"Ollama ist unter {self.base_url} nicht erreichbar. Bitte starte den Ollama-Dienst."
            ) from e
        except Exception as e:
            raise LLMProviderError(f"Modelle konnten nicht von Ollama geladen werden: {e}") from e

    def check_health(self, required_model: Optional[str] = None) -> Tuple[bool, str]:
        try:
            models = self.list_models()
        except LLMProviderError as e:
            return False, str(e)

        target = (required_model or self._model).strip()
        if not models:
            return False, (
                f"Ollama läuft, aber es sind noch keine Modelle installiert. "
                f"Bitte ausführen: ollama pull {target}"
            )

        if target:
            target_base = target.split(":", 1)[0]
            matched = any(
                m == target or m == f"{target}:latest" or (":" not in target and m.split(":", 1)[0] == target_base)
                for m in models
            )
            if not matched:
                return False, (
                    f"Ollama läuft ({len(models)} Modell(e) gefunden), aber '{target}' fehlt. "
                    f"Installieren mit: ollama pull {target}"
                )
        return True, f"Ollama verbunden – Modell '{target}' einsatzbereit ({len(models)} lokal verfügbar)."


def build_ollama_provider_from_config(config: dict, model_override: Optional[str] = None) -> OllamaProvider:
    model = (model_override or config.get("ollama_model_stage1") or "gemma4:26b").strip()
    return OllamaProvider(
        base_url=str(config.get("ollama_base_url", "http://127.0.0.1:11434")),
        model=model,
        think=bool(config.get("ollama_think", False)),
        timeout_sec=int(config.get("ollama_timeout_sec", 180)),
        num_ctx=int(config.get("ollama_num_ctx", 8192)),
        keep_alive=str(config.get("ollama_keep_alive", "10m")),
    )
