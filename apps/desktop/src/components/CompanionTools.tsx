import { useState } from "react";
import { Mic, Square, X } from "lucide-react";

export type VoiceStatus = "idle" | "recording" | "transcribing";
export interface Check { name: string; ok: boolean; message: string }
type Preset = { name: string; task: string };
const key = "computeruse.task-presets.v1";
const quick = ["scroll down", "page up", "new tab", 'click "Save"'];
const button = "rounded-md border border-line bg-white px-2 py-1.5 text-xs hover:bg-[#f3f2ed] disabled:opacity-50";

function loadPresets(): Preset[] {
  try {
    const data: unknown = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(data) ? data.filter((item): item is Preset =>
      typeof item?.name === "string" && typeof item?.task === "string").slice(0, 50) : [];
  } catch { return []; }
}

export function CompanionTools({ task, setTask, busy, voice, voiceMessage, checks, onVoice, onDiagnostics }: {
  task: string; setTask: (value: string) => void; busy: boolean; voice: VoiceStatus; voiceMessage: string; checks: Check[];
  onVoice: (action: "voice_start" | "voice_stop" | "voice_cancel") => void; onDiagnostics: () => void;
}) {
  const [presets, setPresets] = useState(loadPresets);
  const [name, setName] = useState("");
  const [notice, setNotice] = useState("");
  function save(next: Preset[]) {
    try {
      localStorage.setItem(key, JSON.stringify(next));
      setPresets(next);
      setNotice("");
    } catch { setNotice("Could not save presets locally."); }
  }
  const locked = busy || voice !== "idle";
  return (
    <section className="rounded-lg border border-line bg-panel p-4 shadow-soft">
      <h2 className="font-semibold">Quick tools</h2>
      <div className="mt-2 flex flex-wrap gap-1">
        {quick.map(command => <button key={command} className={button} disabled={locked} onClick={() => setTask(command)}>{command}</button>)}
      </div>
      <div className="mt-3 flex items-center gap-2">
        <button className={button + " flex items-center gap-1"} disabled={busy || voice === "transcribing"}
          onClick={() => onVoice(voice === "recording" ? "voice_stop" : "voice_start")}>
          {voice === "recording" ? <Square size={14}/> : <Mic size={14}/>}
          {voice === "recording" ? "Finish recording" : voice === "transcribing" ? "Transcribing…" : "Record voice"}
        </button>
        {voice !== "idle" && <button className={button} onClick={() => onVoice("voice_cancel")}>Cancel</button>}
      </div>
      {voiceMessage && <p className="mt-1 text-xs text-ink/65">{voiceMessage}</p>}
      <div className="mt-3 border-t border-line pt-3">
        <h3 className="text-sm font-semibold">Saved tasks</h3>
        <p className="text-xs text-ink/65">Saved on this device. Avoid including passwords or secrets.</p>
        <div className="mt-2 flex gap-1">
          <input className="min-w-0 flex-1 rounded border border-line bg-white px-2 text-xs" maxLength={80} placeholder="Task name" value={name} onChange={event => setName(event.target.value)}/>
          <button className={button} disabled={locked || !task.trim() || !name.trim() || presets.length >= 50}
            onClick={() => { save([...presets, {name: name.trim(), task: task.trim()}]); setName(""); }}>Save</button>
        </div>
        {notice && <p className="text-xs text-amber">{notice}</p>}
        <ul className="mt-2 max-h-32 overflow-y-auto">
          {presets.map((preset, index) => <li className="flex items-center gap-1 py-1" key={index}>
            <button className={button + " min-w-0 flex-1 truncate text-left"} disabled={locked} onClick={() => setTask(preset.task)} title={preset.name}>{preset.name}</button>
            <button className={button} aria-label={`Delete ${preset.name}`} disabled={locked} onClick={() => save(presets.filter((_, i) => i !== index))}><X size={14}/></button>
          </li>)}
        </ul>
      </div>
      <div className="mt-3 border-t border-line pt-3">
        <button className={button} onClick={onDiagnostics}>Check setup</button>
        {checks.map(check => <div key={check.name} className="mt-2 text-xs"><span className={check.ok ? "text-moss font-semibold" : "text-amber font-semibold"}>{check.ok ? "OK" : "Check"} · {check.name}</span>
          <p className="break-all text-ink/65">{check.message}</p></div>)}
      </div>
    </section>
  );
}
