import argparse
import os
from math import isfinite
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .utils import domain_name

DEFAULT_DOMAINS = ("postman.com", "supabase.com", "vapi.ai")


@dataclass(frozen=True, slots=True)
class Settings:
    domains: tuple[str, ...] = DEFAULT_DOMAINS
    max_pages: int = 5
    timeout: float = 20
    delay: float = 1.5
    page_chars: int = 5500
    context_chars: int = 24000
    output: Path = Path("output/output.json")
    provider: str = "groq"
    model: str = "openai/gpt-oss-120b"
    api_key: str | None = None
    input_rate: float | None = None
    output_rate: float | None = None
    browser_channel: str | None = None
    evidence_input: Path | None = None


def parse_settings() -> Settings:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Enrich company leads from public websites")
    parser.add_argument("--domains", nargs="+", default=DEFAULT_DOMAINS)
    parser.add_argument("--max-pages", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--page-chars", type=int, default=5500)
    parser.add_argument("--context-chars", type=int, default=24000)
    parser.add_argument("--output", type=Path, default=Path("output/output.json"))
    parser.add_argument("--evidence-input", type=Path, help="Reuse website evidence from a previous export")
    parser.add_argument("--provider", choices=("groq", "openai"), default=os.getenv("LLM_PROVIDER", "groq"))
    parser.add_argument("--browser-channel", choices=("msedge", "chrome"))
    parser.add_argument("--model", default=os.getenv("LLM_MODEL"))
    args = parser.parse_args()
    if args.provider not in {"groq", "openai"}:
        parser.error("LLM_PROVIDER must be groq or openai")
    if (not isfinite(args.timeout) or not isfinite(args.delay)
            or min(args.max_pages, args.timeout, args.page_chars, args.context_chars) <= 0
            or args.delay < 1):
        parser.error("Limits must be positive and delay must be at least one second")
    try:
        domains = tuple(dict.fromkeys(map(domain_name, args.domains)))
        rates = [float(os.environ[key]) if os.getenv(key) else None
                 for key in ("LLM_INPUT_USD_PER_MILLION", "LLM_OUTPUT_USD_PER_MILLION")]
        if any(rate is not None and not 0 <= rate < float("inf") for rate in rates):
            raise ValueError("Token rates must be finite and nonnegative")
    except ValueError as exc:
        parser.error(str(exc))
    model = args.model or ("openai/gpt-oss-120b" if args.provider == "groq" else "gpt-4.1-mini")
    return Settings(
        domains=domains, max_pages=args.max_pages, timeout=args.timeout, delay=args.delay,
        page_chars=args.page_chars, context_chars=args.context_chars, output=args.output,
        provider=args.provider, model=model, api_key=os.getenv(f"{args.provider.upper()}_API_KEY", "").strip() or None,
        input_rate=rates[0], output_rate=rates[1], browser_channel=args.browser_channel,
        evidence_input=args.evidence_input,
    )
