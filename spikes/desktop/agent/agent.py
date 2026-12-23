"""Spike agent: the real GPTCraft backend with a fake model, served over stdin/stdout. Opens no port."""
import asyncio, os, pathlib, secrets, sys, tempfile
here = pathlib.Path(__file__).resolve()
sys.path[:0] = [str(here.parent), str(here.parents[3] / "backend")]
data = pathlib.Path(tempfile.mkdtemp(prefix="spike-"))
os.environ.update(DATABASE_URL=f"sqlite:///{(data / 'app.db').as_posix()}", SECRET_KEY=secrets.token_hex(32),
                  GROQ_API_KEY="", GPTCRAFT_WORKSPACE_ROOT=str(data))
from stdio_bridge import serve
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
import app.ai.graph.agent as agent
from app.db import migrate
from app.main import app

agent.get_llm = lambda **kw: GenericFakeChatModel(messages=iter([AIMessage(content="hello from the packaged agent")]))
getattr(migrate, "migrate", getattr(migrate, "main", lambda: None))()

@app.get("/spike/stream")
async def stream(n: int = 100, ms: int = 50):
    async def gen():
        for i in range(n):
            yield f"{i}\n"
            await asyncio.sleep(ms / 1000)
    return StreamingResponse(gen(), media_type="text/plain")

@app.post("/spike/chat")
def chat():
    c = TestClient(app)
    r = c.post("/auth/register", json={"name": "S", "email": "s@example.com", "password": "Spike-Test-1234"})
    t = r.json().get("access_token") or r.json().get("accessToken")
    o = c.post("/chat/stream", headers={"Authorization": f"Bearer {t}"}, json={"message": "hi"}).text
    return JSONResponse({"register": r.status_code, "stream_done": '"done"' in o, "has_text": "packaged" in o})

print("stray print must not corrupt frames")
serve(app)
