"""Discover drawing-capable models at the credential's own API endpoint."""
import json
import os
import re
import urllib.error
import urllib.request

OPENAI = "OpenAI"
DEEPSEEK_PROVIDER = "DeepSeek"
AUTO = "Автоматично"
DEFAULT_MODEL = "gpt-6.2-sol"
TERRA = "gpt-6.1-terra"
DEEPSEEK = "deepseek-flash"
BASE = {OPENAI: "https://api.openai.com/v1", DEEPSEEK_PROVIDER: "https://api.deepseek.com"}
VARIABLE = {OPENAI: "OPENAI_API_KEY", DEEPSEEK_PROVIDER: "DEEPSEEK_API_KEY"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def provider_for(model):
    return DEEPSEEK_PROVIDER if model.startswith("deepseek-") else OPENAI


def saved_key(provider):
    variable = VARIABLE[provider]
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as entry:
                saved = winreg.QueryValueEx(entry, variable)[0].strip()
                if saved:
                    return saved
        except OSError:
            pass
    return os.getenv(variable, "").strip()


def credentials(choice, typed):
    key = typed.strip()
    if not key:
        available = {p: saved_key(p) for p in (BASE if choice == AUTO else [choice])}
        for provider, value in available.items():
            if value:
                return provider, value
        raise ValueError("Постави API ключ или задай потребителска променлива за доставчика.")
    if any(c.isspace() for c in key) or not key.isascii():
        raise ValueError("Ключът съдържа невалидни знаци.")
    recognized = next((p for p in BASE if key == saved_key(p)), None)
    if not recognized and key.startswith(("sk-proj-", "sk-svcacct-")):
        recognized = OPENAI
    if recognized and choice not in (AUTO, recognized):
        raise ValueError(f"Този ключ е за {recognized}. Смени доставчика.")
    if choice == AUTO and not recognized:
        raise ValueError("Избери OpenAI или DeepSeek. Префиксът на този ключ е общ за двата доставчика.")
    return recognized or choice, key


def suitable(provider, item):
    model = item["id"]
    modalities = item.get("input_modalities")
    if modalities is not None and "image" not in modalities:
        return False
    if provider == DEEPSEEK_PROVIDER:
        return model.startswith("deepseek-") and (modalities is not None or model == DEEPSEEK)
    # OpenAI lists IDs without capability metadata. Keep general-purpose
    # reasoning families for the image + function-calling Responses workflow.
    family = r"(?:gpt-(?:[5-9]|[1-9]\d+)(?:\.\d+)?(?:-(?:sol|terra|astra|luna|mini|nano))?|o3|o4-mini)"
    return bool(re.fullmatch(family + r"(?:-\d{4}-\d{2}-\d{2})?", model))


def list_models(provider, key):
    req = urllib.request.Request(BASE[provider] + "/models", headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as res:
            items = json.load(res)["data"]
    except urllib.error.HTTPError as error:
        message = {401: "Невалиден API ключ.", 403: "Ключът няма достъп до списъка.",
                   429: "Достигнат е лимитът за заявки. Опитай отново."}.get(error.code, "Заявката за модели е отказана.")
        raise ValueError(f"{provider} · HTTP {error.code} · {message}") from None
    preferred = (DEFAULT_MODEL, TERRA, DEEPSEEK)
    ids = {x["id"] for x in items if suitable(provider, x)}
    models = [m for m in preferred if m in ids] + sorted(ids.difference(preferred))
    excluded = [x["id"] for x in items if provider == DEEPSEEK_PROVIDER and "image" not in x.get("input_modalities", ["image"])]
    return models, excluded
