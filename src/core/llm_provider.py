import abc
import asyncio
import inspect
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from src.core.secret_store import get_api_key

logger = logging.getLogger(__name__)

PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "ollama": {
        "label": "Ollama (100 % lokal)",
        "base_url": "http://127.0.0.1:11434",
        "is_cloud": False,
        "requires_key": False,
        "default_delay": 0.0,
        "models": ["gemma4:e4b", "qwen3.5:9b", "gemma4:26b", "qwen3.5:35b-a3b", "qwen3.5:2b"],
        "default_model": "gemma4:26b",
    },
    "gemini": {
        "label": "Google Gemini API (Free Tier)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "is_cloud": True,
        "requires_key": True,
        "default_delay": 0.5,
        "models": [
            "gemini-3.5-flash-lite",
            "gemini-4-hydrogen",
            "gemini-helium",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemma-4-26b-a4b-it",
        ],
        "default_model": "gemini-3.5-flash-lite",
    },
}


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


def _parse_retry_after(response: httpx.Response) -> Optional[float]:
    header = response.headers.get("Retry-After") or response.headers.get("retry-after")
    if not header:
        return None
    try:
        val = float(header.strip())
        return max(0.5, min(30.0, val))
    except (ValueError, TypeError):
        return None


def _raise_for_api_status(response: httpx.Response, provider_label: str, model: str) -> None:
    """Wirft eine verständliche deutsche Fehlermeldung ohne API-Key-Leaks."""
    code = response.status_code
    if code < 400:
        return
    detail = (response.text or "")[:240]
    if code == 401:
        raise LLMProviderError(
            f"{provider_label}: API-Key ungültig oder fehlt (HTTP 401). "
            "Bitte prüfe den Key in den Einstellungen."
        )
    if code == 402:
        raise LLMProviderError(
            f"{provider_label}: Kontingent aufgebraucht oder Modell erfordert Bezahltarif (HTTP 402)."
        )
    if code == 403:
        raise LLMProviderError(
            f"{provider_label}: Zugriff verweigert (HTTP 403). Bitte prüfe Key-Rechte/Tarif. {detail}"
        )
    if code == 404:
        raise LLMProviderError(
            f"{provider_label}: Modell '{model}' nicht gefunden oder veraltet (HTTP 404). "
            "Klicke in den Einstellungen auf 'Verbindung testen & Modelle laden'."
        )
    raise LLMProviderError(f"{provider_label}-Fehler HTTP {code}: {detail}")


class LLMProviderError(RuntimeError):
    """Benutzerfreundlicher Fehler bei Kommunikation mit dem lokalen oder externen LLM-Server."""


class QuotaOrLimitError(LLMProviderError):
    """Fehler durch Rate-Limit, erschöpftes Tageskontingent, fehlendes Modell oder Serverüberlastung."""

    def __init__(self, message: str, status_code: int = 429, is_daily_quota: bool = False):
        super().__init__(message)
        self.status_code = int(status_code)
        self.is_daily_quota = bool(is_daily_quota)


class LLMProvider(abc.ABC):
    """Austauschbare Schnittstelle für lokale und optionale Cloud-LLM-Backends."""

    provider_id: str = "custom"
    is_cloud: bool = False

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
        json_schema: Optional[dict],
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


async def call_chat_json(
    provider: LLMProvider,
    system_prompt: str,
    user_prompt: str,
    json_schema: Optional[dict],
    model: Optional[str] = None,
    temperature: float = 0.1,
    max_output_tokens: Optional[int] = None,
    raise_on_quota_fast: bool = False,
) -> Any:
    """Ruft provider.chat_json auf und übergibt optionale Parameter nur, wenn unterstützt."""
    kwargs: Dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "json_schema": json_schema,
        "model": model,
        "temperature": temperature,
    }
    try:
        sig = inspect.signature(provider.chat_json)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if max_output_tokens is not None and (has_var_kw or "max_output_tokens" in sig.parameters):
            kwargs["max_output_tokens"] = max_output_tokens
        if raise_on_quota_fast and (has_var_kw or "raise_on_quota_fast" in sig.parameters):
            kwargs["raise_on_quota_fast"] = raise_on_quota_fast
    except (TypeError, ValueError):
        pass
    return await provider.chat_json(**kwargs)


def _parse_json_content(raw_text: str) -> Any:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Fallback: erstes JSON-Objekt aus umgebendem Text extrahieren
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


class _BaseHttpProvider(LLMProvider):
    """Gemeinsames httpx-Client-Handling und Rate-Limit-Pacing."""

    def __init__(self, timeout_sec: int = 90, min_delay_sec: float = 0.0, max_retries: int = 3):
        self.timeout_sec = max(10, int(timeout_sec))
        self.min_delay_sec = max(0.0, float(min_delay_sec))
        self.max_retries = max(1, int(max_retries))
        self._shared_client: Optional[httpx.AsyncClient] = None
        self._last_request_ts: float = 0.0

    async def __aenter__(self):
        timeout = httpx.Timeout(timeout=float(self.timeout_sec), connect=10.0)
        self._shared_client = httpx.AsyncClient(timeout=timeout)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._shared_client is not None:
            await self._shared_client.aclose()
            self._shared_client = None
        return False

    async def _pace_request(self) -> None:
        if self.min_delay_sec <= 0.0 or self._last_request_ts <= 0.0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        wait = self.min_delay_sec - elapsed
        if wait > 0:
            await asyncio.sleep(wait)

    async def _post_json(
        self,
        url: str,
        payload: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        await self._pace_request()
        timeout = httpx.Timeout(timeout=float(self.timeout_sec), connect=10.0)
        try:
            if self._shared_client is not None:
                return await self._shared_client.post(url, json=payload, headers=headers)
            async with httpx.AsyncClient(timeout=timeout) as client:
                return await client.post(url, json=payload, headers=headers)
        finally:
            self._last_request_ts = time.monotonic()


class OllamaProvider(_BaseHttpProvider):
    """100 % lokaler LLM-Provider auf Basis von Ollama (/api/chat & /api/tags)."""

    provider_id = "ollama"
    is_cloud = False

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
        super().__init__(timeout_sec=timeout_sec, min_delay_sec=0.0, max_retries=max_retries)
        self.base_url = (base_url or "http://127.0.0.1:11434").rstrip("/")
        self._model = (model or "gemma4:26b").strip()
        self.think = bool(think)
        self.num_ctx = max(1024, int(num_ctx))
        self.keep_alive = str(keep_alive if keep_alive is not None else "10m")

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
        json_schema: Optional[dict],
        model: Optional[str] = None,
        temperature: float = 0.1,
        max_output_tokens: Optional[int] = None,
    ) -> Any:
        target_model = (model or self._model).strip()
        effective_ctx = _compute_effective_num_ctx(system_prompt, user_prompt, self.num_ctx)
        options: Dict[str, Any] = {
            "temperature": temperature,
            "num_ctx": effective_ctx,
        }
        if max_output_tokens is not None and int(max_output_tokens) > 0:
            options["num_predict"] = int(max_output_tokens)

        payload: Dict[str, Any] = {
            "model": target_model,
            "stream": False,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "format": json_schema if isinstance(json_schema, dict) else "json",
            "options": options,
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
                pe = data.get("prompt_eval_count") or 0
                ped = (data.get("prompt_eval_duration") or 0) / 1e9
                ev = data.get("eval_count") or 0
                evd = (data.get("eval_duration") or 0) / 1e9
                if pe or ev:
                    logger.debug(
                        "Ollama Timing (%s): prefill=%d tok/%.2fs (%.1f t/s), eval=%d tok/%.2fs (%.1f t/s)",
                        target_model,
                        pe,
                        ped,
                        pe / max(0.001, ped),
                        ev,
                        evd,
                        ev / max(0.001, evd),
                    )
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


class GeminiProvider(_BaseHttpProvider):
    """Google Gemini REST API Provider (Free Tier & Paid Tier, ohne google-genai SDK)."""

    provider_id = "gemini"
    is_cloud = True

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_sec: int = 90,
        min_delay_sec: float = 0.5,
        max_retries: int = 3,
    ):
        super().__init__(timeout_sec=timeout_sec, min_delay_sec=min_delay_sec, max_retries=max_retries)
        self.api_key = (api_key or "").strip()
        self._model = (model or "gemini-3.5-flash-lite").strip()
        self.base_url = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")

    @property
    def default_model(self) -> str:
        return self._model

    def _headers(self) -> Dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    async def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: Optional[dict] = None,
        model: Optional[str] = None,
        temperature: float = 0.1,
        max_output_tokens: Optional[int] = None,
        raise_on_quota_fast: bool = False,
    ) -> Any:
        if not self.api_key:
            raise LLMProviderError(
                "Google Gemini API-Key fehlt. Bitte in den Einstellungen eintragen oder GEMINI_API_KEY setzen."
            )

        target_model = (model or self._model).strip().removeprefix("models/")
        url = f"{self.base_url}/models/{target_model}:generateContent"

        gen_cfg: Dict[str, Any] = {
            "temperature": temperature,
            "responseMimeType": "application/json",
        }
        if max_output_tokens is not None and int(max_output_tokens) > 0:
            gen_cfg["maxOutputTokens"] = int(max_output_tokens)
        lower_m = target_model.lower()
        if "2.5" in lower_m and "flash" in lower_m:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        elif any(tok in lower_m for tok in ("flash", "helium", "hydrogen", "gemini-4")):
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}

        payload: Dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }

        last_error: Optional[Exception] = None
        dropped_thinking = False
        dropped_mime = False

        attempt = 0
        while attempt < self.max_retries:
            try:
                response = await self._post_json(url, payload, headers=self._headers())

                if response.status_code == 400:
                    body_low = (response.text or "").lower()
                    if not dropped_thinking and "thinkingConfig" in payload["generationConfig"]:
                        payload["generationConfig"].pop("thinkingConfig", None)
                        dropped_thinking = True
                        continue
                    if "responsemimetype" in body_low or "response_mime_type" in body_low:
                        if not dropped_mime and "responseMimeType" in payload["generationConfig"]:
                            payload["generationConfig"].pop("responseMimeType", None)
                            dropped_mime = True
                            continue

                if response.status_code in (429, 500, 502, 503, 504):
                    body_low = (response.text or "").lower()
                    is_daily = any(
                        tok in body_low
                        for tok in ("per day", "perday", "daily", "ppd", "rpd", "resource_exhausted")
                    )
                    if raise_on_quota_fast and response.status_code in (429, 503):
                        raise QuotaOrLimitError(
                            f"Google Gemini '{target_model}' Limit/Überlastung (HTTP {response.status_code})",
                            status_code=response.status_code,
                            is_daily_quota=is_daily,
                        )
                    if attempt + 1 < self.max_retries:
                        wait = _parse_retry_after(response) or (2.0 * (2 ** attempt))
                        logger.warning(
                            "Gemini HTTP %d (Versuch %d/%d) – warte %.1fs...",
                            response.status_code,
                            attempt + 1,
                            self.max_retries,
                            wait,
                        )
                        attempt += 1
                        await asyncio.sleep(wait)
                        continue
                    if response.status_code == 429:
                        raise QuotaOrLimitError(
                            "Google Gemini Rate-Limit erreicht (HTTP 429). "
                            "Bitte kurz warten, Batch-Größe erhöhen oder Wasserfall nutzen.",
                            status_code=429,
                            is_daily_quota=is_daily,
                        )

                if response.status_code in (402, 404):
                    detail = (response.text or "")[:200]
                    raise QuotaOrLimitError(
                        f"Google Gemini Modell '{target_model}' nicht verfügbar (HTTP {response.status_code}): {detail}",
                        status_code=response.status_code,
                        is_daily_quota=(response.status_code == 402),
                    )

                _raise_for_api_status(response, "Google Gemini API", target_model)

                data = response.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise LLMProviderError("Google Gemini hat keine Antwort-Kandidaten geliefert.")
                parts = (candidates[0].get("content") or {}).get("parts") or []
                text_parts = [str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
                raw_content = "".join(text_parts).strip()
                if not raw_content:
                    raise LLMProviderError("Google Gemini hat eine leere Antwort zurückgegeben.")
                return _parse_json_content(raw_content)

            except LLMProviderError:
                raise
            except httpx.ReadTimeout as e:
                last_error = e
                attempt += 1
                if attempt >= self.max_retries:
                    raise LLMProviderError(f"Google Gemini Timeout nach {self.timeout_sec}s.") from e
                await asyncio.sleep(1.5)
            except json.JSONDecodeError as e:
                last_error = e
                attempt += 1
                if attempt >= self.max_retries:
                    raise LLMProviderError(f"Google Gemini lieferte kein gültiges JSON: {e}") from e
                await asyncio.sleep(1.0)
            except Exception as e:
                last_error = e
                attempt += 1
                if attempt >= self.max_retries:
                    raise LLMProviderError(f"Google Gemini Fehler: {e}") from e
                await asyncio.sleep(1.0)

        raise LLMProviderError(f"Google Gemini Anfrage fehlgeschlagen: {last_error}")

    def list_models(self) -> List[str]:
        if not self.api_key:
            raise LLMProviderError(
                "Google Gemini API-Key fehlt. Bitte zuerst eintragen oder GEMINI_API_KEY setzen."
            )
        url = f"{self.base_url}/models"
        timeout = httpx.Timeout(timeout=15.0, connect=5.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(url, headers=self._headers())
            _raise_for_api_status(response, "Google Gemini API", self._model)
            data = response.json()
            excluded = ("embedding", "imagen", "veo", "tts", "audio", "aqa", "whisper")
            models: List[str] = []
            for m in data.get("models") or []:
                methods = m.get("supportedGenerationMethods") or []
                if methods and "generateContent" not in methods:
                    continue
                name = str(m.get("name", "")).strip().removeprefix("models/")
                if not name:
                    continue
                if any(ex in name.lower() for ex in excluded):
                    continue
                models.append(name)

            def _sort_key(n: str):
                nl = n.lower()
                prio = 0 if ("flash-lite" in nl or "flash" in nl) else (1 if "gemma" in nl else 2)
                return (prio, n)

            return sorted(set(models), key=_sort_key)
        except LLMProviderError:
            raise
        except Exception as e:
            raise LLMProviderError(f"Gemini-Modelle konnten nicht geladen werden: {e}") from e

    def check_health(self, required_model: Optional[str] = None) -> Tuple[bool, str]:
        if not self.api_key:
            return False, "Google Gemini API-Key fehlt. Bitte eintragen oder GEMINI_API_KEY setzen."
        try:
            models = self.list_models()
        except LLMProviderError as e:
            return False, str(e)

        target = (required_model or self._model).strip().removeprefix("models/")
        if target and models and target not in models:
            return False, (
                f"Gemini verbunden ({len(models)} Modelle), aber '{target}' ist nicht in der Liste. "
                "Bitte ein verfügbares Modell aus dem Dropdown wählen."
            )
        return True, f"Google Gemini verbunden – {len(models)} Modell(e) verfügbar."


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


def build_llm_provider_from_config(
    config: dict,
    model_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
) -> LLMProvider:
    """Zentrale Provider-Factory für lokales Ollama und Google Gemini API."""
    provider_id = str(config.get("ai_provider") or "ollama").strip().lower()
    if provider_id != "gemini":
        return build_ollama_provider_from_config(config, model_override=model_override)

    preset = PROVIDER_PRESETS["gemini"]
    api_key = (api_key_override if api_key_override is not None else get_api_key("gemini")).strip()
    model = (model_override or config.get("api_model_stage1") or preset.get("default_model") or "").strip()
    base_url = str(config.get("api_base_url") or "").strip() or str(preset.get("base_url") or "")
    timeout_sec = int(config.get("api_timeout_sec", 90))
    min_delay_sec = float(config.get("api_min_delay_sec", preset.get("default_delay", 0.5)))

    return GeminiProvider(
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout_sec=timeout_sec,
        min_delay_sec=min_delay_sec,
    )
