#!/usr/bin/env python3

import json
import os
import random
import select
import shutil
import signal
import sys
import tempfile
import termios
import threading
import time
import tty
import uuid
from collections import deque
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import urlsplit

DEFAULT_SERVER_HOST = "localhost:1234"
SERVER_HOST = DEFAULT_SERVER_HOST
OPENAI_BASE_URL = None
PROVIDER = None
MODEL_NAME = None
RUN_MODE = None
TEMPERATURE = 0.85
DELAY_BETWEEN_ROUNDS = 1.0
TPS_WINDOW_SECONDS = 2.0
MODE_TIMEOUT = 5
CONCURRENT_ACTIVE = False

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[90m"
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"

CACHE_DIR = os.path.expanduser("~/.cache")
PROVIDER_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-provider")
MODE_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-mode")
LEGACY_MODEL_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-models.json")
MODEL_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-models-v2.json")
ENDPOINT_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-endpoints.json")
OPENAI_ENDPOINT_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-openai-endpoints.json")
CONCURRENCY_FILE = os.path.join(CACHE_DIR, "lmstudio-benchmark-concurrency")

ENTITIES = [
    "a transparent four-dimensional hypercube penguin wearing a business suit",
    "a blue non-Newtonian banana floating on the boundary of thermodynamic equilibrium",
    "a mechanical clock walking backward counterclockwise while denying its own existence every three seconds",
    "Schrodinger's empiricist philosopher cat living inside a Klein bottle",
    "a gigantic fried egg composed entirely of liquid calculus and quantum entanglement",
    "a non-Euclidean triangle claiming to be 3:04 PM on the eighth day of the week",
    "a dark-matter potato performing heavy metal music toward the imaginary axis",
    "a self-aware strawberry-jam black hole suffering from existential anxiety",
    "a gigantic slipper undergoing Brownian motion in the eleventh dimension of string theory",
    "a melancholic French baguette written entirely in binary code",
]

ACTIONS = [
    "is attempting to derive the gravitational singularity matrix of a carousel from the B-flat structure of Beethoven's Ninth Symphony",
    "is deeply questioning why it exists inside a three-valued logical system in which propositions are neither true nor false",
    "claims that if every spoon in the universe became liquid, gravitational acceleration would become the imaginary power of negative square root seven",
    "is searching for a straw forgotten by time inside a self-referential maze based on Godel's incompleteness theorem",
    "is using Hegelian dialectics to prove that a silent scream is the ultimate expression of universal entropy increase",
    "is arguing that if sunlight were actually composed of molten cheddar cheese, shadows would possess metaphysical existence beyond spacetime",
    "is trapped in a recursive abyss while determining whether thinking about thinking about thought is merely an invalid operation defined by the concept of thought itself",
]

CONSTRAINTS = [
    "Strictly apply formal logic, quantum topology, and absurdist philosophy through at least fifteen layers of recursive inference without skipping intermediate reasoning.",
    "Exhaustively investigate contradictory counterexamples, construct three independent self-refutations, and then attempt a rigorous proof by contradiction.",
    "Construct a cross-dimensional symbolic axiomatic system and derive its necessary relationship with the thermodynamic heat death of the universe.",
    "Decompose the proposition semantically and formally, then analyze the behavior of its truth table during hypothetical parallel-universe collapse.",
    "Perform an unusually deep and highly interconnected reasoning process, exploring competing hypotheses, internal contradictions, edge cases, and alternative interpretations before reaching a conclusion.",
]

stats = {
    "total_rounds": 0,
    "successful_rounds": 0,
    "failed_rounds": 0,
    "total_time": 0.0,
    "total_reasoning_tokens": 0,
    "total_content_tokens": 0,
    "total_output_tokens": 0,
    "all_round_tps": [],
    "estimated_rounds": 0,
}


def generate_absurd_prompt():
    e1, e2 = random.sample(ENTITIES, 2)
    action = random.choice(ACTIONS)
    constraint = random.choice(CONSTRAINTS)
    gibberish = "".join(random.choices("§±×÷∆∇√∞≈≠≡≤≥⌠⌡αβγδεζηθλμξπρστυφχψω", k=8))
    return f"""EXTREME LOGICAL AND ABSURDIST METAPHYSICAL REASONING TASK

Symbolic cipher: {gibberish}

Assume the existence of a bizarre dimension beyond ordinary causality.

Within this dimension, {e1} and {e2} are undergoing a deeply coupled interaction while one of them {action}.

Analyze this surreal proposition with maximal logical depth and rigorous multi-stage reasoning.

Requirements:

1. Construct a formal axiomatic framework describing the entities, their ontology, causal structure, and geometric relationships.

2. {constraint}

3. Identify hidden assumptions, contradictions, paradoxes, degenerate cases, and alternative interpretations.

4. Construct multiple competing models of the scenario and determine whether they are mutually consistent.

5. Analyze the consequences for spacetime continuity, causality, information theory, thermodynamics, and mathematical consistency.

6. Determine whether the proposition can be assigned a meaningful truth value under classical logic, paraconsistent logic, modal logic, or a custom logical system.

7. Derive the catastrophic philosophical consequences this scenario would have for deciding what to eat for breakfast tomorrow.

Use extensive deep reasoning before producing the final answer. Explore as many logically relevant possibilities, counterarguments, and contradictions as necessary before arriving at a final philosophical conclusion."""


def update_term_title(text):
    sys.stdout.write(f"\033]0;{text}\007")
    sys.stdout.flush()


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def clear_line():
    sys.stdout.write("\r\033[2K")
    sys.stdout.flush()


def get_attr(obj, names, default=None):
    if obj is None:
        return default
    return next((value for name in names if (value := getattr(obj, name, None)) is not None), default)


def get_fragment_token_count(fragment):
    try:
        return max(0, int(get_attr(fragment, ["tokens_count", "token_count"], 0) or 0))
    except (TypeError, ValueError):
        return 0


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Unable to read settings {path}: {exc}") from exc


def atomic_save_json(path, data):
    directory = os.path.dirname(path)
    temp_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as f:
            temp_path = f.name
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temp_path, path)
        temp_path = None
    except OSError as exc:
        raise RuntimeError(f"Unable to save settings {path}: {exc}") from exc
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def choose_menu(title, options, selected=0, auto_timeout=None, auto_indices=()):
    """Return the selected index, or None on Esc."""
    if not sys.stdin.isatty():
        raise RuntimeError("Interactive selection requires a TTY.")
    if not options:
        raise ValueError("Menu must contain at least one option.")
    selected = min(max(selected, 0), len(options) - 1)
    stdin_fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(stdin_fd)
    deadline = time.monotonic() + auto_timeout if auto_timeout is not None else None
    last_view = None
    try:
        tty.setcbreak(stdin_fd)
        while True:
            countdown = deadline is not None and selected in auto_indices
            remaining = max(0, int(deadline - time.monotonic() + 0.999)) if countdown else None
            view = (selected, remaining)
            if view != last_view:
                clear_screen()
                print(f"{BOLD}{title}{RESET}  {DIM}({selected + 1}/{len(options)}){RESET}\n")
                visible = max(3, shutil.get_terminal_size((80, 24)).lines - 7)
                first = min(max(0, selected - visible // 2), max(0, len(options) - visible))
                if first:
                    print(f"{DIM}  ↑ {first} more{RESET}")
                for index in range(first, min(len(options), first + visible)):
                    name = options[index]
                    print(f"{GREEN}{BOLD}> {name}{RESET}" if index == selected else f"  {name}")
                if first + visible < len(options):
                    print(f"{DIM}  ↓ {len(options) - first - visible} more{RESET}")
                hint = "↑/↓  Enter  |  Esc: Back"
                if countdown:
                    hint += f"  |  Auto {remaining}s"
                print(f"\n{DIM}{hint}{RESET}", flush=True)
                last_view = view
            if countdown and time.monotonic() >= deadline:
                return selected
            if not select.select([sys.stdin], [], [], 0.1)[0]:
                continue
            key = os.read(stdin_fd, 1).decode("utf-8", errors="ignore")
            if key == "\x03":
                raise KeyboardInterrupt
            if key in ("\r", "\n"):
                return selected
            if key == "\x1b":
                sequence = ""
                while len(sequence) < 2 and select.select([sys.stdin], [], [], 0.05)[0]:
                    sequence += os.read(stdin_fd, 1).decode("ascii", errors="ignore")
                if sequence in ("[A", "[B"):
                    selected = (selected + (-1 if sequence == "[A" else 1)) % len(options)
                    if auto_timeout is not None:
                        deadline = time.monotonic() + auto_timeout
                elif not sequence:
                    return None
    finally:
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_settings)


def read_last_choice(path, allowed, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            val = f.read().strip()
        return val if val in allowed else fallback
    except OSError:
        return fallback


def save_last_choice(path, value):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(value)
    except OSError as exc:
        raise RuntimeError(f"Unable to save selection {path}: {exc}") from exc


def select_provider():
    values = ["lmstudio", "openai"]
    options = ["LM Studio (native SDK)", "OpenAI-compatible API"]
    last = read_last_choice(PROVIDER_FILE, values, "lmstudio")
    selected = values.index(last)
    choice = choose_menu("Select backend", options, selected, MODE_TIMEOUT, range(2))
    if choice is None:
        raise KeyboardInterrupt
    provider = values[choice]
    save_last_choice(PROVIDER_FILE, provider)
    return provider


def select_run_mode():
    values = ["benchmark", "infinite"]
    last = read_last_choice(MODE_FILE, values, "infinite")
    selected = values.index(last)
    choice = choose_menu("Select mode", ["Benchmark", "Infinite"], selected, MODE_TIMEOUT, range(2))
    if choice is None:
        raise KeyboardInterrupt
    mode = values[choice]
    save_last_choice(MODE_FILE, mode)
    return mode


def valid_lm_endpoint(value):
    """LM Studio's native SDK uses host:port, not an HTTP URL."""
    if not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    try:
        parsed = urlsplit("//" + value)
        return (
            parsed.hostname is not None
            and parsed.port is not None
            and 1 <= parsed.port <= 65535
            and parsed.username is None
            and parsed.password is None
            and not parsed.path and not parsed.query and not parsed.fragment
            and (value.startswith("[") or value.count(":") == 1)
        )
    except ValueError:
        return False


def normalize_openai_endpoint(value):
    """OpenAI compatible API base URL; custom paths such as /v1 are allowed."""
    value = value.strip().rstrip("/")
    if not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query or parsed.fragment
        ):
            return None
        _ = parsed.port
        return value
    except ValueError:
        return None


def load_endpoints(provider):
    if provider == "lmstudio":
        path, default, validator = ENDPOINT_FILE, DEFAULT_SERVER_HOST, valid_lm_endpoint
    else:
        path, default, validator = OPENAI_ENDPOINT_FILE, None, normalize_openai_endpoint
    data = read_json(path, {"endpoints": [default] if default is not None else [], "last_endpoint": default})
    if not isinstance(data, dict) or not isinstance(data.get("endpoints"), list):
        raise RuntimeError(f"Invalid endpoint settings in {path}.")
    endpoints = data["endpoints"]
    if any(not isinstance(x, str) or not validator(x) for x in endpoints) or len(set(endpoints)) != len(endpoints):
        raise RuntimeError(f"Invalid endpoint list in {path}.")
    last = data.get("last_endpoint")
    if last not in endpoints:
        last = endpoints[0] if endpoints else None
    return endpoints, last


def save_endpoints(provider, endpoints, last):
    path = ENDPOINT_FILE if provider == "lmstudio" else OPENAI_ENDPOINT_FILE
    atomic_save_json(path, {"endpoints": endpoints, "last_endpoint": last})


def select_endpoint(provider):
    endpoints, last = load_endpoints(provider)
    while True:
        options = endpoints + ["+ Add endpoint", "- Delete endpoint"]
        selected = endpoints.index(last) if last in endpoints else len(endpoints)
        backend_name = "LM Studio" if provider == "lmstudio" else "OpenAI-compatible"
        choice = choose_menu(f"Select {backend_name} endpoint", options, selected, MODE_TIMEOUT, range(len(endpoints)))
        if choice is None:
            raise KeyboardInterrupt
        if choice < len(endpoints):
            last = endpoints[choice]
            save_endpoints(provider, endpoints, last)
            return last
        if choice == len(endpoints):
            clear_screen()
            print(f"{BOLD}Add endpoint{RESET}")
            if provider == "lmstudio":
                raw = input("Host:port (e.g. 192.168.1.10:1234; blank to cancel): ").strip()
                endpoint = raw if valid_lm_endpoint(raw) else None
            else:
                raw = input("Base URL (e.g. http://localhost:1234/v1; blank to cancel): ").strip()
                endpoint = normalize_openai_endpoint(raw)
            if not raw:
                continue
            if not endpoint:
                print("Invalid endpoint format. Press Enter to continue.")
                input()
                continue
            if endpoint in endpoints:
                print("Endpoint already exists. Press Enter to continue.")
                input()
                continue
            endpoints.append(endpoint)
            last = endpoint
            save_endpoints(provider, endpoints, last)
        else:
            if not endpoints:
                clear_screen()
                print("No endpoints to delete. Press Enter to continue.")
                input()
                continue
            choice = choose_menu("Delete endpoint", endpoints + ["Back"])
            if choice is None or choice == len(endpoints):
                continue
            removed = endpoints.pop(choice)
            if last == removed:
                last = endpoints[0] if endpoints else None
            save_endpoints(provider, endpoints, last)


def profile_key(provider, endpoint):
    return f"{provider}|{endpoint}"


def validate_model_list(models):
    return (
        isinstance(models, list)
        and all(isinstance(x, str) and bool(x.strip()) and x == x.strip() for x in models)
        and len(set(models)) == len(models)
    )


def load_model_profiles():
    data = read_json(MODEL_FILE, None)
    if data is not None:
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            raise RuntimeError(f"Invalid model settings in {MODEL_FILE}.")
        for key, profile in data["profiles"].items():
            if (not isinstance(key, str) or not isinstance(profile, dict)
                    or not validate_model_list(profile.get("models"))):
                raise RuntimeError(f"Invalid model settings in {MODEL_FILE}.")
        return data["profiles"]

    old = read_json(LEGACY_MODEL_FILE, None)
    if old is None:
        return {}
    if not isinstance(old, dict) or not validate_model_list(old.get("models")):
        raise RuntimeError(f"Invalid legacy model settings in {LEGACY_MODEL_FILE}.")
    old_endpoints = read_json(ENDPOINT_FILE, {})
    last_endpoint = old_endpoints.get("last_endpoint") if isinstance(old_endpoints, dict) else None
    if not isinstance(last_endpoint, str) or not valid_lm_endpoint(last_endpoint):
        last_endpoint = DEFAULT_SERVER_HOST
    models = old["models"]
    last = old.get("last_model")
    if last not in models:
        last = models[0] if models else None
    return {profile_key("lmstudio", last_endpoint): {"models": models, "last_model": last}}


def load_models(provider, endpoint):
    profiles = load_model_profiles()
    entry = profiles.get(profile_key(provider, endpoint), {"models": [], "last_model": None})
    models = list(entry["models"])
    last = entry.get("last_model")
    if last not in models:
        last = models[0] if models else None
    return models, last


def save_models(provider, endpoint, models, last):
    profiles = load_model_profiles()
    profiles[profile_key(provider, endpoint)] = {"models": models, "last_model": last}
    atomic_save_json(MODEL_FILE, {"profiles": profiles})


def import_lmstudio():
    try:
        import lmstudio as lms
        return lms
    except ImportError as exc:
        raise RuntimeError("LM Studio SDK is not installed. Run: pip install lmstudio") from exc


def import_openai():
    try:
        from openai import OpenAI
        return OpenAI
    except ImportError as exc:
        raise RuntimeError("OpenAI SDK is not installed. Run: pip install openai") from exc


def openai_api_key(base_url):
    key = os.getenv("BENCHMARK_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not key and urlsplit(base_url).hostname == "api.openai.com":
        raise RuntimeError("Official OpenAI API requires OPENAI_API_KEY (or BENCHMARK_API_KEY).")
    return key or "not-needed"


def create_openai_client(base_url):
    OpenAI = import_openai()
    return OpenAI(base_url=base_url, api_key=openai_api_key(base_url), timeout=60.0, max_retries=0)


def discover_models(provider, endpoint):
    if provider == "lmstudio":
        lms = import_lmstudio()
        with lms.Client(endpoint) as client:
            candidates = client.llm.list_downloaded()
            found = [get_attr(x, ["model_key", "key"]) for x in candidates]
    else:
        with create_openai_client(endpoint) as client:
            found = [x.id for x in client.models.list().data]
    return sorted({x for x in found if isinstance(x, str) and x.strip()})


def select_model(provider, endpoint):
    models, last = load_models(provider, endpoint)
    while True:
        options = models + ["↻ Discover available models", "+ Add model", "- Delete model"]
        selected = models.index(last) if last in models else len(models)
        choice = choose_menu("Select model (saved per endpoint)", options, selected, MODE_TIMEOUT, range(len(models)))
        if choice is None:
            raise KeyboardInterrupt
        if choice < len(models):
            last = models[choice]
            save_models(provider, endpoint, models, last)
            return last
        if choice == len(models):
            clear_screen()
            print("Discovering available models from the selected endpoint...")
            try:
                discovered = discover_models(provider, endpoint)
            except Exception as exc:
                print(f"{RED}Discovery failed: {exc}{RESET}")
                print("You can add a model identifier manually. Press Enter to continue.")
                input()
                continue
            new = [name for name in discovered if name not in models]
            models.extend(new)
            if not models:
                print("No models returned by the endpoint. Add a model manually.")
                input("Press Enter to continue.")
            else:
                if last not in models:
                    last = models[0]
                save_models(provider, endpoint, models, last)
            continue
        if choice == len(models) + 1:
            clear_screen()
            print(f"{BOLD}Add model{RESET}")
            name = input("Model identifier (blank to cancel): ").strip()
            if not name:
                continue
            if name in models:
                print("Model already exists. Press Enter to continue.")
                input()
                continue
            models.append(name)
            last = name
            save_models(provider, endpoint, models, last)
            continue
        if not models:
            clear_screen()
            print("No models to delete. Press Enter to continue.")
            input()
            continue
        choice = choose_menu("Delete model", models + ["Back"])
        if choice is None or choice == len(models):
            continue
        removed = models.pop(choice)
        if last == removed:
            last = models[0] if models else None
        save_models(provider, endpoint, models, last)


def select_concurrency():
    try:
        with open(CONCURRENCY_FILE, encoding="utf-8") as f:
            last = int(f.read().strip())
        if last <= 0:
            last = 1
    except (OSError, ValueError):
        last = 1
    while True:
        counts = sorted(set([1, 2, 4, 8, 16, last]))
        options = [f"{count} request{'s' if count != 1 else ''}" for count in counts] + ["Custom..."]
        choice = choose_menu("Select concurrency", options, counts.index(last), MODE_TIMEOUT, range(len(counts)))
        if choice is None:
            raise KeyboardInterrupt
        if choice == len(counts):
            clear_screen()
            print(f"{BOLD}Custom concurrency{RESET}")
            value = input("Number of concurrent requests (positive integer, blank to cancel): ").strip()
            if not value:
                continue
            if not value.isascii() or not value.isdigit() or int(value) <= 0:
                print("Enter a positive integer. Press Enter to continue.")
                input()
                continue
            count = int(value)
        else:
            count = counts[choice]
        save_last_choice(CONCURRENCY_FILE, str(count))
        return count


def build_chat():
    prompt = generate_absurd_prompt()
    cache_buster = f"[{uuid.uuid4().hex[:8]}-{time.time_ns()}]"
    system_prompt = (
        f"{cache_buster} You are an extreme philosophical reasoning engine. "
        "Generate an extremely long, continuous stream of rigorous reasoning. "
        "Continuously explore new hypotheses, contradictions, counterexamples, recursive implications, "
        "alternative logical systems, mathematical formalisms, edge cases, and philosophical consequences. "
        "Avoid summarizing or concluding. Do not voluntarily stop the reasoning process."
    )
    if PROVIDER == "lmstudio":
        lms = import_lmstudio()
        chat = lms.Chat(system_prompt)
        chat.add_user_message(prompt)
    else:
        chat = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]
    return chat, cache_buster


def flatten_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(flatten_text(x) for x in value)
    if isinstance(value, dict):
        return str(value.get("text") or value.get("content") or "")
    return ""


class OpenAIStreamAdapter:
    """Adapt streamed chat.completions chunks to the LM Studio stream interface.

    Use streamed token IDs when the endpoint supplies them; otherwise estimate
    from UTF-8 text bytes / 4. Final server usage takes precedence when present.
    """

    def __init__(self, client, model_name, messages, temperature):
        self.client = client
        self.model_name = model_name
        self.messages = messages
        self.temperature = temperature
        self._stream = None
        self._result = None
        self._estimated_bytes = 0
        self._estimated_reasoning_bytes = 0
        self._emitted_tokens = 0
        self._fallback_bytes = 0
        self._fallback_tokens = 0
        self._usage = None
        self._finish_reason = "unknown"
        self._started = None
        self._first_text = None

    def _make_stream(self):
        kwargs = dict(model=self.model_name, messages=self.messages, stream=True,
                      stream_options={"include_usage": True}, temperature=self.temperature,
                      extra_body={"return_token_ids": True})
        for _ in range(4):
            try:
                return self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                message = str(exc).lower()
                status = getattr(exc, "status_code", None)
                if status not in (400, 422):
                    raise
                if "extra_body" in kwargs and ("return_token_ids" in message or "extra_body" in message):
                    del kwargs["extra_body"]
                    continue
                if "stream_options" in kwargs and ("stream_options" in message or "include_usage" in message):
                    del kwargs["stream_options"]
                    continue
                if "temperature" in kwargs and "temperature" in message:
                    del kwargs["temperature"]
                    continue
                raise
        raise RuntimeError("OpenAI-compatible endpoint rejected streaming options.")

    def __iter__(self):
        self._started = time.perf_counter()
        self._stream = self._make_stream()
        try:
            for chunk in self._stream:
                if getattr(chunk, "usage", None) is not None:
                    self._usage = chunk.usage
                for choice in (getattr(chunk, "choices", None) or []):
                    if getattr(choice, "finish_reason", None):
                        self._finish_reason = choice.finish_reason
                    delta = getattr(choice, "delta", None)
                    ids = getattr(choice, "token_ids", None)
                    if ids is None:
                        ids = (getattr(choice, "model_extra", None) or {}).get("token_ids")
                    if ids is not None:
                        if ids and self._first_text is None:
                            self._first_text = time.perf_counter()
                        self._emitted_tokens += len(ids)
                        yield SimpleNamespace(tokens_count=len(ids), reasoning_type="none")
                    if delta is None:
                        continue
                    extras = getattr(delta, "model_extra", None) or {}
                    reasoning = flatten_text(
                        get_attr(delta, ["reasoning_content", "reasoning"], None)
                        or extras.get("reasoning_content") or extras.get("reasoning")
                    )
                    content = flatten_text(getattr(delta, "content", None))
                    for text, phase in ((reasoning, "reasoning"), (content, "none")):
                        if not text:
                            continue
                        if self._first_text is None:
                            self._first_text = time.perf_counter()
                        size = len(text.encode("utf-8"))
                        self._estimated_bytes += size
                        if phase == "reasoning":
                            self._estimated_reasoning_bytes += size
                        if ids is None:
                            self._fallback_bytes += size
                            new_estimate = round(self._fallback_bytes / 4)
                            delta_tokens = max(0, new_estimate - self._fallback_tokens)
                            self._fallback_tokens = new_estimate
                            self._emitted_tokens += delta_tokens
                            yield SimpleNamespace(tokens_count=delta_tokens, reasoning_type=phase)
        finally:
            self._stream.close()
            self._stream = None
            finished = time.perf_counter()
            usage = self._usage
            exact_total = getattr(usage, "completion_tokens", None)
            exact_reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None)
            estimate_reasoning = round(self._estimated_reasoning_bytes / 4)
            result_total = int(exact_total) if exact_total is not None else self._emitted_tokens
            reasoning = int(exact_reasoning) if exact_reasoning is not None else estimate_reasoning
            reasoning = max(0, min(reasoning, result_total))
            duration = finished - self._first_text if self._first_text else 0.0
            self._result = SimpleNamespace(stats=SimpleNamespace(
                predicted_tokens_count=result_total,
                reasoning_output_tokens=reasoning,
                prompt_tokens_count=getattr(usage, "prompt_tokens", None),
                stop_reason=self._finish_reason,
                time_to_first_token_sec=(self._first_text - self._started) if self._first_text else None,
                tokens_per_second=result_total / duration if duration > 0 else 0.0,
                token_count_estimated=exact_total is None,
                reasoning_count_estimated=exact_reasoning is None,
            ))

    def result(self):
        if self._result is None:
            raise RuntimeError("Stream has not completed.")
        return self._result

    def cancel(self):
        # Capture the reference once: the streaming thread may clear it concurrently.
        stream = self._stream
        if stream is not None:
            stream.close()


class OpenAIModel:
    def __init__(self, client, model_name):
        self.client = client
        self.model_name = model_name

    def respond_stream(self, chat, config=None, on_prompt_processing_progress=None):
        return OpenAIStreamAdapter(self.client, self.model_name, chat,
                                   (config or {}).get("temperature", TEMPERATURE))


@contextmanager
def model_session():
    """Each parallel worker has its own client and model wrapper."""
    if PROVIDER == "lmstudio":
        lms = import_lmstudio()
        with lms.Client(SERVER_HOST) as client:
            yield client.llm.model(MODEL_NAME)
    else:
        with create_openai_client(OPENAI_BASE_URL) as client:
            yield OpenAIModel(client, MODEL_NAME)


def is_estimated(result_stats):
    return bool(getattr(result_stats, "token_count_estimated", False))


def print_summary(summary=None):
    stats = summary if summary is not None else globals()["stats"]
    print()
    print(f"{BOLD}Benchmark Summary{RESET}")
    print("─" * 64)
    print(f"Rounds             {stats['total_rounds']}")
    print(f"Successful         {stats['successful_rounds']}")
    print(f"Failed             {stats['failed_rounds']}")
    print(f"Reasoning tokens   {stats['total_reasoning_tokens']:,}")
    print(f"Output tokens      {stats['total_content_tokens']:,}")
    print(f"Total tokens       {stats['total_output_tokens']:,}")
    if stats["successful_rounds"]:
        print(f"Average round      {stats['total_time'] / stats['successful_rounds']:.2f} s")
    if stats["all_round_tps"]:
        print(f"Average TPS        {sum(stats['all_round_tps']) / len(stats['all_round_tps']):.2f}")
    if stats["estimated_rounds"]:
        print(f"Estimated rounds   {stats['estimated_rounds']} (endpoint omitted usage)")
    print("─" * 64)


def sigint_handler(signum, frame):
    if CONCURRENT_ACTIVE:
        raise KeyboardInterrupt
    update_term_title("")
    if RUN_MODE == "benchmark":
        clear_line()
        print_summary()
        sys.exit(0)
    print()
    sys.exit(0)


signal.signal(signal.SIGINT, sigint_handler)


def print_benchmark_header(round_idx, cache_buster):
    print(f"{BOLD}Reasoning Benchmark{RESET}  {DIM}Round {round_idx}{RESET}")
    print(f"{DIM}{PROVIDER} | {MODEL_NAME}{RESET}")
    print(f"{DIM}Cache salt: {cache_buster}{RESET}")
    print("─" * 64)


def run_round(model, round_idx):
    chat, cache_buster = build_chat()
    print_benchmark_header(round_idx, cache_buster)
    request_start = time.perf_counter()
    first_token_time = None
    live_total_tokens = live_reasoning_tokens = 0
    token_samples = deque()
    phase = "Prefill"
    current_tps = 0.0

    def on_prompt_progress(progress):
        clear_line()
        print(f"{YELLOW}Prefill{RESET}     {BOLD}{progress * 100:6.2f}%{RESET}", end="", flush=True)
        update_term_title(f"Round {round_idx} | Prefill {progress * 100:.1f}%")

    prediction_stream = model.respond_stream(chat, config={"temperature": TEMPERATURE},
                                              on_prompt_processing_progress=on_prompt_progress)
    try:
        for fragment in prediction_stream:
            now = time.perf_counter()
            if first_token_time is None:
                first_token_time = now
            fragment_tokens = get_fragment_token_count(fragment)
            reasoning_type = get_attr(fragment, ["reasoning_type"], "none")
            live_total_tokens += fragment_tokens
            if reasoning_type == "reasoning":
                phase = "Reasoning"
                live_reasoning_tokens += fragment_tokens
            else:
                phase = "Output"
            token_samples.append((now, live_total_tokens))
            cutoff = now - TPS_WINDOW_SECONDS
            while len(token_samples) > 2 and token_samples[0][0] < cutoff:
                token_samples.popleft()
            if len(token_samples) >= 2:
                oldest_time, oldest_tokens = token_samples[0]
                duration = now - oldest_time
                if duration > 0:
                    current_tps = (live_total_tokens - oldest_tokens) / duration
            phase_color = CYAN if phase == "Reasoning" else GREEN
            approx = "≈" if PROVIDER == "openai" else ""
            clear_line()
            print(f"{phase_color}{phase:<10}{RESET} {BOLD}{approx}{current_tps:7.2f} t/s{RESET}  "
                  f"{DIM}{approx}{live_total_tokens:,} tokens{RESET}", end="", flush=True)
            update_term_title(f"Round {round_idx} | {phase} | {approx}{current_tps:.1f} t/s | "
                              f"{approx}{live_total_tokens} tokens")
        result = prediction_stream.result()
    finally:
        clear_line()

    end_time = time.perf_counter()
    total_duration = end_time - request_start
    result_stats = get_attr(result, ["stats"])
    exact_total_tokens = get_attr(result_stats,
                                  ["predicted_tokens_count", "total_output_tokens", "tokens_count"],
                                  live_total_tokens)
    exact_tps = get_attr(result_stats, ["tokens_per_second"])
    exact_ttft = get_attr(result_stats,
                          ["time_to_first_token_sec", "time_to_first_token_seconds", "time_to_first_token"])
    exact_reasoning_tokens = get_attr(result_stats,
                                      ["reasoning_output_tokens", "reasoning_tokens_count", "reasoning_tokens"])
    input_tokens = get_attr(result_stats, ["prompt_tokens_count", "input_tokens"])
    stop_reason = get_attr(result_stats, ["stop_reason"], "unknown")
    exact_total_tokens = int(exact_total_tokens or 0)
    if exact_reasoning_tokens is None:
        reasoning_tokens = (round(exact_total_tokens * (live_reasoning_tokens / live_total_tokens))
                            if live_total_tokens > 0 else 0)
    else:
        reasoning_tokens = int(exact_reasoning_tokens)
    reasoning_tokens = max(0, min(reasoning_tokens, exact_total_tokens))
    content_tokens = max(0, exact_total_tokens - reasoning_tokens)
    ttft = float(exact_ttft) if exact_ttft is not None else (
        first_token_time - request_start if first_token_time is not None else 0.0)
    generation_duration = end_time - first_token_time if first_token_time is not None else 0.0
    final_tps = (float(exact_tps) if exact_tps is not None else
                 exact_total_tokens / generation_duration if generation_duration > 0 else 0.0)
    estimated = is_estimated(result_stats)
    approx = "≈" if estimated else ""

    print(f"{BOLD}Round {round_idx} Results{RESET}")
    print("─" * 64)
    if input_tokens is not None:
        print(f"Input tokens        {int(input_tokens):,}")
    print(f"TTFT                {ttft * 1000:.1f} ms")
    reasoning_approx = "≈" if estimated or bool(getattr(result_stats, "reasoning_count_estimated", False)) else ""
    print(f"Reasoning tokens    {reasoning_approx}{reasoning_tokens:,}")
    print(f"Output tokens       {reasoning_approx}{content_tokens:,}")
    print(f"Total output tokens {approx}{exact_total_tokens:,}")
    print(f"Average TPS         {approx}{final_tps:.2f}")
    print(f"Generation time     {generation_duration:.2f} s")
    print(f"Request time        {total_duration:.2f} s")
    print(f"Stop reason         {stop_reason}")
    if estimated:
        print(f"{YELLOW}Note: token counts are estimated; this endpoint did not return usage.{RESET}")
    elif reasoning_approx:
        print(f"{YELLOW}Note: reasoning/output split is estimated; endpoint did not return reasoning usage.{RESET}")
    print("─" * 64)

    stats["successful_rounds"] += 1
    stats["total_time"] += total_duration
    stats["total_reasoning_tokens"] += reasoning_tokens
    stats["total_content_tokens"] += content_tokens
    stats["total_output_tokens"] += exact_total_tokens
    stats["all_round_tps"].append(final_tps)
    stats["estimated_rounds"] += int(estimated)
    update_term_title(f"Round {round_idx} complete | {approx}{final_tps:.1f} t/s | {exact_total_tokens} tokens")


def run_benchmark(model):
    round_idx = 1
    clear_screen()
    while True:
        stats["total_rounds"] += 1
        try:
            run_round(model, round_idx)
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            stats["failed_rounds"] += 1
            clear_line()
            print(f"{RED}{BOLD}Request failed{RESET}")
            print(f"{RED}{exc}{RESET}")
        round_idx += 1
        if DELAY_BETWEEN_ROUNDS > 0:
            time.sleep(DELAY_BETWEEN_ROUNDS)
        print()


def run_concurrent(concurrency):
    """Keep one independent streaming request active per worker."""
    global CONCURRENT_ACTIVE
    stop = threading.Event()
    changed = threading.Event()
    round_barrier = (threading.Barrier(
        concurrency, action=lambda: stop.wait(DELAY_BETWEEN_ROUNDS)
    ) if RUN_MODE == "benchmark" else None)
    workers = []
    states = [dict(lock=threading.Lock(), live=0, observed=0, committed=0,
                   active=False, completed=0, failed=0, estimated=0, unverified=0, error="",
                   stream=None, phase="Waiting", progress=0.0, token_samples=deque(), round=0, salt="pending",
                   reasoning=0, result_reasoning=0, result_content=0, result_total=0, result_time=0.0, result_tps=[])
              for _ in range(concurrency)]
    samples = deque()
    started = time.monotonic()
    header_drawn = False

    def worker(index):
        state = states[index]
        while not stop.is_set():
            try:
                with model_session() as model:
                    while not stop.is_set():
                        chat, cache_buster = build_chat()
                        with state["lock"]:
                            state["round"] += 1
                            state["salt"] = cache_buster
                            state["active"] = True
                            state["live"] = 0
                            state["reasoning"] = 0
                            request_started = time.monotonic()
                            state["phase"] = "Prefill"
                            state["progress"] = 0.0
                            state["token_samples"].clear()
                        changed.set()
                        stream = None
                        try:
                            def on_progress(progress):
                                with state["lock"]:
                                    state["progress"] = progress
                                changed.set()

                            stream = model.respond_stream(chat, config={"temperature": TEMPERATURE},
                                                          on_prompt_processing_progress=on_progress)
                            with state["lock"]:
                                state["stream"] = stream
                            # Ctrl+C may arrive while respond_stream() is starting.
                            if stop.is_set():
                                stream.cancel()
                            else:
                                for fragment in stream:
                                    if stop.is_set():
                                        stream.cancel()
                                        break
                                    tokens = get_fragment_token_count(fragment)
                                    if tokens:
                                        with state["lock"]:
                                            state["live"] += tokens
                                            state["observed"] += tokens
                                            state["phase"] = ("Reasoning" if get_attr(fragment, ["reasoning_type"], "none") == "reasoning" else "Output")
                                            if state["phase"] == "Reasoning":
                                                state["reasoning"] += tokens
                                            now = time.monotonic()
                                            state["token_samples"].append((now, state["live"]))
                                            while len(state["token_samples"]) > 2 and state["token_samples"][1][0] <= now - TPS_WINDOW_SECONDS:
                                                state["token_samples"].popleft()
                                        changed.set()
                            if stop.is_set():
                                with state["lock"]:
                                    state["committed"] += state["live"]
                                    state["unverified"] += int(state["live"] > 0)
                                    state["live"] = 0
                                    state["active"] = False
                                break
                            result_stats = get_attr(stream.result(), ["stats"])
                            exact = get_attr(result_stats,
                                             ["predicted_tokens_count", "total_output_tokens", "tokens_count"])
                            with state["lock"]:
                                # Final usage replaces the provisional stream count.
                                # Without usage, retain the observed/estimated count.
                                result_total = max(0, int(exact)) if exact is not None else state["live"]
                                result_reasoning = get_attr(result_stats, ["reasoning_output_tokens", "reasoning_tokens_count", "reasoning_tokens"], state["reasoning"])
                                result_reasoning = min(result_total, max(0, int(result_reasoning or 0)))
                                duration = time.monotonic() - request_started
                                state["result_total"] += result_total
                                state["result_reasoning"] += result_reasoning
                                state["result_content"] += result_total - result_reasoning
                                state["result_time"] += duration
                                state["result_tps"].append(get_attr(result_stats, ["tokens_per_second"], result_total / duration if duration else 0))
                                state["committed"] += result_total
                                state["live"] = 0
                                state["active"] = False
                                state["phase"] = "Done"
                                state["completed"] += 1
                                state["estimated"] += int(exact is None or is_estimated(result_stats))
                        except Exception as exc:
                            with state["lock"]:
                                state["committed"] += state["live"]
                                state["unverified"] += int(state["live"] > 0)
                                state["live"] = 0
                                state["active"] = False
                                state["phase"] = "Failed"
                                if not stop.is_set():
                                    state["failed"] += 1
                                    state["error"] = str(exc).replace("\n", " ")[:180]
                            if stop.is_set() or stop.wait(1.0):
                                break
                        finally:
                            with state["lock"]:
                                if state["stream"] is stream:
                                    state["stream"] = None
                            changed.set()
                        if round_barrier is not None:
                            try:
                                round_barrier.wait()
                            except threading.BrokenBarrierError:
                                return
            except Exception as exc:
                with state["lock"]:
                    state["active"] = False
                    state["phase"] = "Failed"
                    state["failed"] += 1
                    state["error"] = str(exc).replace("\n", " ")[:180]
                changed.set()
                if stop.wait(1.0):
                    break

    def draw(final=False):
        nonlocal header_drawn
        now = time.monotonic()
        snapshots = []
        for state in states:
            with state["lock"]:
                snapshot = state.copy()
                snapshot["token_samples"] = list(state["token_samples"])
                snapshots.append(snapshot)
        total = sum(item["committed"] + item["live"] for item in snapshots)
        observed_tokens = sum(item["observed"] for item in snapshots)
        active = sum(item["active"] for item in snapshots)
        completed = sum(item["completed"] for item in snapshots)
        failed = sum(item["failed"] for item in snapshots)
        estimated_completed = sum(item["estimated"] for item in snapshots)
        unverified = sum(item["unverified"] for item in snapshots)
        # Live output is provisional; completed requests use server usage
        # when available. Failed/cancelled partial output is unverified.
        total_prefix = "≈" if active or estimated_completed or unverified else ""
        tps_prefix = "≈" if PROVIDER == "openai" else ""
        last_error = next((item["error"] for item in reversed(snapshots) if item["error"]), "")
        samples.append((now, observed_tokens))
        while len(samples) > 2 and samples[1][0] <= now - TPS_WINDOW_SECONDS:
            samples.popleft()
        elapsed = now - samples[0][0]
        tps = max(0.0, (observed_tokens - samples[0][1]) / elapsed) if elapsed > 0 else 0.0
        if final:
            clear_line()
            if RUN_MODE == "benchmark":
                print_summary(dict(
                    total_rounds=max(1, min(item["round"] for item in snapshots)),
                    successful_rounds=completed, failed_rounds=failed,
                    total_reasoning_tokens=sum(item["result_reasoning"] for item in snapshots),
                    total_content_tokens=sum(item["result_content"] for item in snapshots),
                    total_output_tokens=sum(item["result_total"] for item in snapshots),
                    total_time=sum(item["result_time"] for item in snapshots),
                    all_round_tps=[value for item in snapshots for value in item["result_tps"]],
                    estimated_rounds=estimated_completed,
                ))
            else:
                print(f"{BOLD}Concurrent Summary{RESET}")
                print(f"Total output tokens  {total_prefix}{total:,}")
                print(f"Active requests      {active}/{concurrency}")
                print(f"Completed requests   {completed}")
                print(f"Failed requests      {failed}")
                print(f"Elapsed              {now - started:.1f} s")
                if estimated_completed:
                    print(f"Estimated results    {estimated_completed} (endpoint omitted exact usage)")
                if unverified:
                    print(f"Unverified partials  {unverified} (failed/cancelled requests)")
                if active:
                    print(f"{YELLOW}Note: active requests still have provisional token counts.{RESET}")
                if last_error:
                    print(f"{RED}Last error: {last_error}{RESET}")
            update_term_title("")
        else:
            width = max(1, shutil.get_terminal_size((80, 24)).columns - 1)
            status = f"TPS {tps_prefix}{tps:.2f} | Tokens {total_prefix}{total:,} | Active {active}/{concurrency}"
            for part in (f"Done {completed}", f"Failed {failed}"):
                if len(status) + 3 + len(part) <= width:
                    status += " | " + part
            if RUN_MODE == "benchmark":
                if header_drawn:
                    sys.stdout.write("\r\033[4A")
                rounds = max(1, min(item["round"] for item in snapshots))
                salts = snapshots[0]["salt"]
                if concurrency > 1:
                    salts += f" (+{concurrency - 1})"
                for line in (
                    f"{BOLD}Reasoning Benchmark{RESET}  {DIM}Round {rounds}{RESET}",
                    f"{DIM}{PROVIDER} | {MODEL_NAME}{RESET}",
                    f"{DIM}Cache salt: {salts}{RESET}",
                    "─" * 64,
                ):
                    sys.stdout.write("\r\033[2K" + line + "\n")
                header_drawn = True
                phases = [item["phase"] for item in snapshots if item["active"]]
                phase = ("Reasoning" if "Reasoning" in phases else
                         "Output" if "Output" in phases else
                         "Prefill" if phases else "Waiting")
                if phase == "Prefill":
                    progress = sum(item["progress"] for item in snapshots if item["active"]) / max(1, active)
                    clear_line()
                    print(f"{YELLOW}Prefill{RESET}     {BOLD}{progress * 100:6.2f}%{RESET}", end="", flush=True)
                else:
                    phase_color = CYAN if phase == "Reasoning" else GREEN
                    clear_line()
                    print(f"{phase_color}{phase:<10}{RESET} {BOLD}{tps_prefix}{tps:7.2f} t/s{RESET}  "
                          f"{DIM}{total_prefix}{total:,} tokens{RESET}", end="", flush=True)
            else:
                sys.stdout.write("\r\033[2K" + status[:width])
                sys.stdout.flush()
            update_term_title(f"{tps_prefix}{tps:.1f} t/s | {total_prefix}{total:,} tokens | {active}/{concurrency} active")

    CONCURRENT_ACTIVE = True
    try:
        for index in range(concurrency):
            thread = threading.Thread(target=worker, args=(index,), daemon=True)
            workers.append(thread)
            thread.start()
        clear_screen()
        if RUN_MODE != "benchmark":
            print(f"{BOLD}Infinite | Concurrent requests: {concurrency}{RESET}")
            print(f"{DIM}{PROVIDER} | {MODEL_NAME} | Ctrl+C to stop{RESET}\n")
        draw()
        while True:
            changed.wait()
            changed.clear()
            draw()
    except KeyboardInterrupt:
        stop.set()
        if round_barrier is not None:
            round_barrier.abort()

        # Do not wait for another token to request cancellation: a worker may
        # be blocked inside the stream iterator. Cancel concurrently so even a
        # blocking SDK cancel() cannot freeze the main thread.
        def request_cancel(stream):
            try:
                stream.cancel()
            except Exception:
                pass  # The worker will handle any error from its stream.

        for state in states:
            with state["lock"]:
                stream = state["stream"]
            if stream is not None:
                threading.Thread(target=request_cancel, args=(stream,), daemon=True).start()

        deadline = time.monotonic() + 5.0
        for thread in workers:
            thread.join(max(0, deadline - time.monotonic()))
        draw(final=True)
        remaining = sum(thread.is_alive() for thread in workers)
        if remaining:
            print(f"{YELLOW}Warning: {remaining} worker(s) did not stop within 5 s; "
                  f"requests may still be blocked. Exiting with daemon workers.{RESET}")
    finally:
        CONCURRENT_ACTIVE = False


def run():
    global PROVIDER, RUN_MODE, MODEL_NAME, SERVER_HOST, OPENAI_BASE_URL
    try:
        PROVIDER = select_provider()
        RUN_MODE = select_run_mode()
        endpoint = select_endpoint(PROVIDER)
        if PROVIDER == "lmstudio":
            SERVER_HOST = endpoint
        else:
            OPENAI_BASE_URL = endpoint
        MODEL_NAME = select_model(PROVIDER, endpoint)
        concurrency = select_concurrency()
        clear_screen()
        if RUN_MODE == "infinite" or concurrency > 1:
            run_concurrent(concurrency)
        else:
            with model_session() as model:
                run_benchmark(model)
    except KeyboardInterrupt:
        clear_screen()
        update_term_title("")
        print("Canceled.")
    except RuntimeError as exc:
        update_term_title("")
        print(f"{RED}{exc}{RESET}", file=sys.stderr)


if __name__ == "__main__":
    run()
