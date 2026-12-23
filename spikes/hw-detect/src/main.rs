use serde_json::json;
#[cfg(target_os="macos")]
fn gpus()->Vec<serde_json::Value>{ use objc2_metal::*; 
  MTLCreateSystemDefaultDevice().map(|d| vec![json!({"name":d.name().to_string(),"limit":d.recommendedMaxWorkingSetSize(),"unified":d.hasUnifiedMemory()})]).unwrap_or_default() }
#[cfg(windows)]
fn gpus()->Vec<serde_json::Value>{ use windows::Win32::Graphics::Dxgi::*; let mut v=vec![];
  unsafe{ if let Ok(f)=CreateDXGIFactory1::<IDXGIFactory1>(){ let mut i=0; while let Ok(a)=f.EnumAdapters1(i){ i+=1;
    if let Ok(d)=a.GetDesc1(){ v.push(json!({"name":String::from_utf16_lossy(&d.Description).trim_end_matches('\0'),"dedicated":d.DedicatedVideoMemory,"shared":d.SharedSystemMemory,"software":d.Flags & 2 != 0})) } } } } 
  let nv=nvml_wrapper::Nvml::init().is_ok(); v.push(json!({"nvml":nv})); v }
fn main(){ let mut s=sysinfo::System::new().expect("sysinfo"); s.refresh_memory(); s.refresh_cpu_all();
  println!("{}",json!({"cpu":s.cpus().first().map(|c|c.brand().to_string()),"cores":s.cpus().len(),"ram":s.total_memory(),"gpus":gpus()})); }
