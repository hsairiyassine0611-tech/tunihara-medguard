"""LLM choice in one place: LLM_PROVIDER=groq (default), ollama (local fallback) or none (tests, offline)."""
import os


def get_llm():
    provider = os.environ.get("LLM_PROVIDER", "groq").lower()
    if provider == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(model=os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
                        temperature=0, timeout=30, max_retries=2)
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=os.environ.get("OLLAMA_MODEL", "qwen3:8b"),
                          base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                          temperature=0, reasoning=False)
    return None  # "none": the agent falls back to its deterministic rules
