import { Cpu } from "lucide-react";
import type { ModelInfo, PlannerProvider } from "../lib/types";

interface Props {
  models: ModelInfo[];
  selectedModel: string;
  provider: PlannerProvider;
  decisionModel: string;
  onProviderChange: (value: PlannerProvider) => void;
  onDecisionModel: (value: string) => void;
  onChange: (model: string) => void;
  onRefresh: () => void;
}

const field = "w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-moss";

export function ModelSelector({ models, selectedModel, provider, decisionModel, onProviderChange, onDecisionModel, onChange, onRefresh }: Props) {
  const cloudSelected = provider === "ollama" && [selectedModel, decisionModel].some(model =>
    model.trim().toLowerCase().split(":").pop() === "cloud" || model.trim().toLowerCase().endsWith("-cloud"));
  return (
    <section className="rounded-lg border border-line bg-panel p-4 shadow-soft">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 font-semibold"><Cpu size={18} /> Planner</div>
        <button className="rounded-md border border-line px-3 py-1.5 text-sm hover:bg-white" type="button" onClick={onRefresh}>Refresh</button>
      </div>
      <label className="mb-2 block text-xs">Provider
        <select className={field} value={provider} onChange={(event) => onProviderChange(event.target.value as PlannerProvider)}>
          <option value="ollama">Ollama (local server)</option>
          <option value="openai-compatible">OpenAI-compatible</option>
        </select>
      </label>
      {provider === "openai-compatible" && <p className="mb-2 text-xs text-amber">Uses the configured endpoint. Remote access requires explicit environment opt-in; screenshots and UI labels may be transmitted.</p>}
      <label className="block text-xs">Vision model
        <input className={field} list="planner-models" value={selectedModel} onChange={(event) => onChange(event.target.value)} placeholder="Select or enter model ID" />
      </label>
      <datalist id="planner-models">{models.map((model) => <option key={model.name} value={model.name}>{[model.vision ? "Vision" : "", provider === "ollama" && model.cloud ? "Cloud" : ""].filter(Boolean).join(" · ")}</option>)}</datalist>
      <label className="mt-2 block text-xs">Text decision model (optional)
        <input className={field} list="planner-models" value={decisionModel} onChange={(event) => onDecisionModel(event.target.value)} placeholder="Disabled — vision only" />
      </label>
      {cloudSelected && <p className="mt-2 text-xs text-amber">Cloud model selected. Ollama forwards task data and screenshots to its cloud service; an Ollama account is required.</p>}
      <div className="mt-2 text-xs text-ink/65">{models.length === 0 ? "No models loaded. Exact local commands can still work." : `${models.length} models available. Vision capability depends on the model.`}</div>
    </section>
  );
}
