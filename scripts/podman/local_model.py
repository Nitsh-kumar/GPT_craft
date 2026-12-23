"""Development only: run the unchanged app with an OpenAI-compatible server in place of the cloud model.

Used inside the container that scripts/dev_podman.py starts with --llm-url.
"""
import os

import uvicorn
from langchain_openai import ChatOpenAI

import app.ai.graph.agent as agent


def local_llm(**_):
    return ChatOpenAI(
        base_url=os.environ["LOCAL_LLM_URL"], api_key=os.environ.get("LOCAL_LLM_KEY") or "not-needed",
        model=os.environ["LOCAL_LLM_MODEL"], max_tokens=512, max_retries=0, stream_usage=True)


agent.get_llm = local_llm

from app.main import app as application  # noqa: E402  (the replacement above must come first)

uvicorn.run(application, host="0.0.0.0", port=8000)
