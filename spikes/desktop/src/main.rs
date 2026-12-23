// Throwaway proof: window + Python agent over stdin/stdout, no port. Results go to the file in SPIKE_OUT.
use process_wrap::std::*;
use serde_json::{json, Value};
use std::{env, io::{BufRead, BufReader, Write}, process::{Command, Stdio}, sync::Mutex, time::Instant};
use tauri::{Emitter, Manager, State, WebviewUrl, WebviewWindowBuilder};

struct S { t0: Instant, stdin: Mutex<Option<std::process::ChildStdin>>, res: Mutex<Value>, _child: Mutex<Box<dyn ChildWrapper>> }
fn var(k: &str, d: &str) -> String { env::var(k).unwrap_or_else(|_| d.into()) }
fn send(s: &S, v: Value) { if let Some(i) = s.stdin.lock().unwrap().as_mut() { let _ = writeln!(i, "{v}"); } }
fn save(s: &S) { let r = s.res.lock().unwrap(); if let Ok(p) = env::var("SPIKE_OUT") { let _ = std::fs::write(p, r.to_string()); } }

#[tauri::command]
fn ui_ready(s: State<S>, w: tauri::WebviewWindow) {
    s.res.lock().unwrap()["ui_ready_ms"] = json!(s.t0.elapsed().as_millis() as u64);
    if var("SPIKE_HIDE", "1") == "1" { let _ = w.hide(); }
    std::thread::spawn({ let w = w.clone(); move || { std::thread::sleep(std::time::Duration::from_secs(3)); let s = w.state::<S>(); s.res.lock().unwrap()["window_visible"] = json!(w.is_visible().unwrap_or(true)); save(&s); } });
    save(&s);
    send(&s, json!({"id":"chat","method":"POST","path":"/spike/chat"}));
    send(&s, json!({"id":"long","method":"GET","path":format!("/spike/stream?n={}&ms={}", var("SPIKE_N","200"), var("SPIKE_MS","50"))}));
}
#[tauri::command]
fn report(s: State<S>, app: tauri::AppHandle, received: u64, gaps: u64, max_gap_ms: u64, hidden: bool) {
    { let mut r = s.res.lock().unwrap(); r["received"] = json!(received); r["gaps"] = json!(gaps); r["max_gap_ms"] = json!(max_gap_ms); r["hidden"] = json!(hidden); r["done"] = json!(true); }
    save(&s);
    if var("SPIKE_HOLD", "0") == "0" { s.stdin.lock().unwrap().take(); std::thread::sleep(std::time::Duration::from_millis(1500)); app.exit(0); }
}
fn main() {
    let t0 = Instant::now();
    let mut c = Command::new(env::var("SPIKE_PYTHON").expect("SPIKE_PYTHON"));
    c.arg("-u").arg(env::var("SPIKE_AGENT").expect("SPIKE_AGENT")).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit());
    #[cfg(windows)] { use std::os::windows::process::CommandExt; c.creation_flags(0x0800_0000); }
    let mut w = CommandWrap::from(c);
    #[cfg(windows)] w.wrap(JobObject).wrap(KillOnDrop);
    #[cfg(unix)] w.wrap(ProcessGroup::leader());
    let mut child = w.spawn().expect("agent starts");
    let (stdin, out) = (child.stdin().take(), child.stdout().take().unwrap());
    let st = S { t0, stdin: Mutex::new(stdin), res: Mutex::new(json!({"agent_pid": child.id(), "app_pid": std::process::id()})), _child: Mutex::new(child) };
    tauri::Builder::default().manage(st).invoke_handler(tauri::generate_handler![ui_ready, report]).setup(move |app| {
        let h = app.handle().clone();
        let mut out = Some(out);
        let mut go = move || { let out = out.take().unwrap(); let h = h.clone(); std::thread::spawn(move || {
            let s = h.state::<S>(); let mut sent = 0u64; let mut chat = String::new();
            for l in BufReader::new(out).lines().map_while(Result::ok) {
                let Ok(v) = serde_json::from_str::<Value>(&l) else { s.res.lock().unwrap()["bad_frames"] = json!(true); continue };
                if v.get("ready").is_some() { s.res.lock().unwrap()["agent_ready_ms"] = json!(s.t0.elapsed().as_millis() as u64); }
                let d = v.get("data").and_then(Value::as_str);
                match v["id"].as_str() {
                    Some("chat") => { if let Some(d) = d { chat.push_str(d) } if v.get("end").is_some() { s.res.lock().unwrap()["chat"] = serde_json::from_str(&chat).unwrap_or(json!(chat)); save(&s); } }
                    Some("long") => { if let Some(d) = d { sent += d.matches('\n').count() as u64; let _ = h.emit("data", d); } if v.get("end").is_some() { s.res.lock().unwrap()["sent"] = json!(sent); save(&s); let _ = h.emit("end", ()); } }
                    _ => {}
                }
            }
        }); };
        go();
        WebviewWindowBuilder::new(app, "main", WebviewUrl::default()).title("Desktop spike").inner_size(600.0, 400.0).background_throttling(if var("SPIKE_THROTTLE","default")=="off" { tauri::utils::config::BackgroundThrottlingPolicy::Disabled } else { tauri::utils::config::BackgroundThrottlingPolicy::Suspend }).build()?;
        Ok(())
    }).run(tauri::generate_context!()).expect("app runs");
}
