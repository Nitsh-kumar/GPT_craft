"""Serve an ASGI app over newline-JSON frames on stdin/stdout. No socket."""
import asyncio,json,os,sys,threading
def serve(app):
    out=os.fdopen(os.dup(1),"wb",buffering=0); os.dup2(2,1); sys.stdout=sys.stderr   # stray prints cannot corrupt frames
    lock=threading.Lock(); inflight={}
    def emit(m):
        with lock: out.write(json.dumps(m).encode()+b"\n")
    async def call(m,q):
        body=json.dumps(m.get("body")).encode() if m.get("body") is not None else b""
        path,_,qs=m["path"].partition("?")
        hdr=[(b"host",b"core.local"),(b"content-type",b"application/json"),(b"content-length",str(len(body)).encode())]+[(k.lower().encode(),v.encode()) for k,v in m.get("headers",{}).items()]
        sc={"type":"http","asgi":{"version":"3.0","spec_version":"2.4"},"http_version":"1.1","method":m["method"],"scheme":"http","path":path,"raw_path":path.encode(),"query_string":qs.encode(),"headers":hdr,"client":None,"server":None,"root_path":""}
        first=[True]
        async def receive():
            if first[0]: first[0]=False; return {"type":"http.request","body":body,"more_body":False}
            await q.wait(); return {"type":"http.disconnect"}
        async def send(e):
            if e["type"]=="http.response.start": emit({"id":m["id"],"status":e["status"]})
            elif e.get("body"): emit({"id":m["id"],"data":e["body"].decode()})
        try: await app(sc,receive,send)
        except Exception as x: emit({"id":m["id"],"error":type(x).__name__})
        finally: emit({"id":m["id"],"end":True}); inflight.pop(m["id"],None)
    async def main():
        loop=asyncio.get_running_loop(); stop=asyncio.Event(); tasks=set()
        def handle(m):
            if "cancel" in m:
                if m["cancel"] in inflight: inflight[m["cancel"]].set()
                return
            q=inflight[m["id"]]=asyncio.Event(); t=loop.create_task(call(m,q)); tasks.add(t); t.add_done_callback(tasks.discard)
        def rd():
            for line in sys.stdin.buffer: loop.call_soon_threadsafe(handle,json.loads(line))
            loop.call_soon_threadsafe(stop.set)           # EOF = parent gone
        threading.Thread(target=rd,daemon=True).start(); emit({"ready":True}); await stop.wait()
        for q in inflight.values(): q.set()
        if tasks: await asyncio.wait(tasks,timeout=3)
    asyncio.run(main())
