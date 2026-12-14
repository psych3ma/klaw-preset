"""환경 설정 — 값은 전부 환경변수로 바꿀 수 있습니다 (코드 수정 없이 서버별 설정).

프로젝트 루트의 `.env` 가 있으면 먼저 읽습니다. 이미 셸에 있는 값이 우선입니다.
다만 화면 확인용 임시 키(sk-local…)는 파일이 가진 실제 키를 가리지 않습니다.
"""
import os
from dataclasses import dataclass
from typing import Optional

from dotenv import dotenv_values, load_dotenv

PLACEHOLDER_KEY_PREFIX = "sk-local"


def apply_env_file(path: Optional[str] = None) -> None:
    load_dotenv(path)
    current = os.getenv("OPENAI_API_KEY", "")
    file_key = (dotenv_values(path).get("OPENAI_API_KEY") or "").strip().strip('"').strip("'")
    if current.startswith(PLACEHOLDER_KEY_PREFIX) and file_key and not file_key.startswith(PLACEHOLDER_KEY_PREFIX):
        os.environ["OPENAI_API_KEY"] = file_key


apply_env_file()


def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


@dataclass(frozen=True)
class Settings:
    law_mcp_url: str = _env("LAW_MCP_URL", "https://www.law.go.kr/lawmcp")
    mcp_timeout: float = float(_env("MCP_TIMEOUT", "20"))
    mcp_retries: int = int(_env("MCP_RETRIES", "2"))           # 네트워크 오류 시 재시도 횟수
    llm_model: str = _env("LLM_MODEL", "gpt-4o-mini")
    embedding_model: str = _env("EMBEDDING_MODEL", "text-embedding-3-small")
    chroma_dir: str = _env("CHROMA_DIR", "data/chroma")
    category_csv: str = _env("CATEGORY_CSV", "data/questions.csv")
    category_sep: str = _env("CATEGORY_SEP", " - ")             # '기업 - 조세·관세' → 대분류 / 소분류
    search_court: str = _env("SEARCH_COURT", "대법원")
    search_display: int = int(_env("SEARCH_DISPLAY", "20"))
    max_cases: int = int(_env("MAX_CASES", "3"))
    source_char_limit: int = int(_env("SOURCE_CHAR_LIMIT", "6000"))  # LLM 에 넘길 판결문 발췌 길이


settings = Settings()
