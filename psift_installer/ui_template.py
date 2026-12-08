"""Shared HTML/CSS/JS UI template for the live GUI server and static demo export."""

from __future__ import annotations

import json
from typing import Any


DEMO_FETCH_SHIM = """
<script>
(function() {
  const DEMO_HARDWARE = {
    gpus: [{ name: "NVIDIA GeForce RTX 3090 Ti", vram_mib: 24576, vram_gb: 24.0, vendor: "nvidia" }],
    total_vram_gb: 24.0,
    system_ram_gb: 31.8,
    effective_memory_gb: 24.0,
    compute_mode: "gpu",
    is_wsl2: true,
    has_systemd: false,
    nvidia_smi_path: "/usr/lib/wsl/lib/nvidia-smi",
    warnings: [
      "WSL2 detected: /proc/meminfo reflects WSL2's capped VM memory rather than total physical host RAM.",
      "WSL2 without active systemd: psift launcher will manage `ollama serve` directly with context env vars."
    ]
  };
  const DEMO_MODELS = [
    { tag: "phi4-mini", vendor: "Microsoft", origin: "US", min_vram_gb: 8, default_ctx: 32768, tier: "8gb", fits_detected_hardware: true, notes: "Default for 8 GB GPUs (RTX 2080 / 4060 Laptop); supports Ollama tools." },
    { tag: "llama3.1:8b", vendor: "Meta", origin: "US", min_vram_gb: 8, default_ctx: 24576, tier: "8gb", fits_detected_hardware: true, notes: "8B US model with native Ollama tools." },
    { tag: "granite3.3:8b", vendor: "IBM", origin: "US", min_vram_gb: 8, default_ctx: 24576, tier: "8gb", fits_detected_hardware: true, notes: "8B US model with native Ollama tools." },
    { tag: "gpt-oss:20b", vendor: "OpenAI", origin: "US", min_vram_gb: 16, default_ctx: 32768, tier: "16gb", fits_detected_hardware: true, notes: "Default for 16 GB & 24 GB (verified 100% GPU at 32K ctx on RTX 3090 Ti)." },
    { tag: "mistral-nemo", vendor: "Mistral AI", origin: "EU", min_vram_gb: 16, default_ctx: 32768, tier: "16gb", fits_detected_hardware: true, notes: "12B EU/NVIDIA model with native Ollama tools." },
    { tag: "mistral-small3.2", vendor: "Mistral AI", origin: "EU", min_vram_gb: 32, default_ctx: 32768, tier: "32gb", fits_detected_hardware: false, notes: "24B dense EU model; needs >= 32 GB VRAM at 32K ctx." },
    { tag: "devstral", vendor: "Mistral AI", origin: "EU", min_vram_gb: 32, default_ctx: 32768, tier: "32gb", fits_detected_hardware: false, notes: "Agentic 24B dense EU CLI model; needs >= 32 GB VRAM." },
    { tag: "gpt-oss:120b", vendor: "OpenAI", origin: "US", min_vram_gb: 80, default_ctx: 131072, tier: "80gb", fits_detected_hardware: false, notes: "Requires 80 GB+ VRAM or high-RAM workstation." }
  ];
  const JOBS = {};
  let jobSeq = 1;
  const jsonResp = (obj, status = 200) => new Response(JSON.stringify(obj), {
    status, headers: { "Content-Type": "application/json" }
  });
  window.fetch = async function(url, opts = {}) {
    const method = (opts.method || "GET").toUpperCase();
    const body = opts.body ? JSON.parse(opts.body) : {};
    if (url === "/api/state" && method === "GET") {
      return jsonResp({
        demo_mode: true,
        hardware: DEMO_HARDWARE,
        models: DEMO_MODELS,
        ollama_installed: true,
        claude_installed: true
      });
    }
    if (url === "/api/bedrock/discover" && method === "POST") {
      return jsonResp({
        ok: true,
        models: [
          { model_id: "us.anthropic.claude-sonnet-4-20250514-v1:0", provider: "Anthropic", name: "Claude Sonnet 4 (US)", is_claude: true, requires_litellm: false },
          { model_id: "openai.gpt-oss-120b-1:0", provider: "OpenAI", name: "GPT-OSS 120B", is_claude: false, requires_litellm: true },
          { model_id: "amazon.nova-pro-v1:0", provider: "Amazon", name: "Amazon Nova Pro", is_claude: false, requires_litellm: true }
        ]
      });
    }
    if (url === "/api/paths/check" && method === "POST") {
      const results = {};
      for (const [k, v] of Object.entries(body.paths || {})) {
        results[k] = { path: v, exists: Boolean(v && !v.includes("missing")) };
      }
      return jsonResp({ ok: true, results });
    }
    if (url === "/api/preview-command" && method === "POST") {
      const b = body.backend || "ollama";
      const cmd = ["./install.sh", "--backend", b];
      if (body.model) cmd.push("--model", body.model);
      if (b === "bedrock") cmd.push("--region", body.region || "us-east-1");
      if (body.credential_mode) cmd.push("--credential-mode", body.credential_mode);
      if (body.permission_profile === "dfir-safe") cmd.push("--permission-profile", "dfir-safe");
      if (body.context_window) cmd.push("--context-window", String(body.context_window));
      return jsonResp({ ok: true, command: cmd.join(" ") });
    }
    if (url === "/api/install" && method === "POST") {
      const id = "demo-" + (jobSeq++);
      JOBS[id] = {
        status: "done",
        ok: true,
        logs: [
          "[DEMO] Validated configuration (zero secrets persisted)",
          "[DEMO] Hardware: GPU effective=24.0 GB (WSL2=true, systemd=false)",
          "[DEMO] Deployed CLAUDE.md + 5 skills with agentskills.io YAML frontmatter",
          "[DEMO] Applied permission profile: " + (body.permission_profile || "upstream"),
          "[DEMO] Context: num_ctx=" + (body.context_window || 65536) + " + CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=27%",
          "[DEMO] Installed launcher -> ~/.local/bin/psift"
        ]
      };
      return jsonResp({ ok: true, job_id: id });
    }
    if (url.startsWith("/api/jobs/") && method === "GET") {
      const id = url.split("/").pop();
      return jsonResp(JOBS[id] || { status: "error", ok: false, logs: ["Job not found"] });
    }
    return jsonResp({ ok: false, error: "Unsupported demo endpoint: " + url }, 404);
  };
})();
</script>
"""


def render_gui_html(csrf_token: str = "", demo_mode: bool = False) -> str:
    """Render the installer web UI HTML, optionally injecting the static demo fetch shim."""
    shim = DEMO_FETCH_SHIM if demo_mode else ""
    banner = (
        '<span class="badge badge-warn">DEMO PREVIEW (Simulated Responses)</span>'
        if demo_mode
        else '<span class="badge badge-ok">LOCALHOST SECURE SESSION</span>'
    )
    token_json = json.dumps(csrf_token)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>protocol-sift Multi-Backend Installer</title>
{shim}
<style>
  :root {{
    --bg: #0d1117; --panel: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #8b949e; --accent: #58a6ff;
    --ok: #3fb950; --warn: #d29922; --err: #f85149;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 980px; margin: 0 auto; }}
  header {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 18px; flex-wrap: wrap; }}
  h1 {{ font-size: 1.4rem; margin: 0; }}
  .badge {{ font-size: 0.75rem; font-weight: 600; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); }}
  .badge-ok {{ color: var(--ok); border-color: var(--ok); }}
  .badge-warn {{ color: var(--warn); border-color: var(--warn); }}
  .policy-note {{
    background: #131d2a; border: 1px solid #26486e; border-radius: 8px;
    padding: 10px 14px; font-size: 0.9rem; margin-bottom: 16px;
  }}
  .panel {{
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 16px; margin-bottom: 16px;
  }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; margin-bottom: 16px; }}
  .card {{
    background: var(--panel); border: 2px solid var(--border); border-radius: 10px;
    padding: 14px; cursor: pointer; transition: border-color .15s;
  }}
  .card.active {{ border-color: var(--accent); background: #141d2b; }}
  .card h3 {{ margin: 0 0 6px; font-size: 1.02rem; }}
  .card p {{ margin: 0; color: var(--muted); font-size: 0.85rem; }}
  .grid2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; }}
  label {{ display: block; font-size: 0.85rem; color: var(--muted); margin-bottom: 4px; }}
  input[type=text], input[type=number], select {{
    width: 100%; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--bg); color: var(--text); font-size: 0.92rem;
  }}
  .row {{ margin-bottom: 12px; }}
  .checks {{ display: flex; flex-wrap: wrap; gap: 16px; margin-top: 8px; }}
  .checks label {{ display: flex; align-items: center; gap: 6px; color: var(--text); cursor: pointer; }}
  .actions {{ display: flex; gap: 10px; flex-wrap: wrap; margin-top: 12px; }}
  button {{
    padding: 9px 16px; border-radius: 7px; border: 1px solid var(--border);
    background: #21262d; color: var(--text); font-weight: 600; cursor: pointer;
  }}
  button.primary {{ background: #238636; border-color: #2ea043; color: #fff; }}
  button:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  pre {{
    background: #010409; border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; overflow-x: auto; font-size: 0.84rem; color: #c9d1d9; white-space: pre-wrap;
  }}
  .muted {{ color: var(--muted); font-size: 0.85rem; }}
  .warn-text {{ color: var(--warn); font-size: 0.86rem; }}
  .err-text {{ color: var(--err); font-size: 0.86rem; }}
  .hidden {{ display: none; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>protocol-sift Multi-Backend Installer</h1>
      <div class="muted">SANS SIFT / WSL2 Workstation Setup &mdash; User-space install, zero stored secrets</div>
    </div>
    {banner}
  </header>

  <div class="policy-note">
    <strong>Security Policy:</strong> Direct public Anthropic API calls are disabled. Use <strong>AWS Bedrock</strong> (Claude native or Converse models via local LiteLLM), <strong>Local Ollama</strong>, or <strong>Airgap Offline</strong>. Privileged OS packages use terminal <code>sudo</code>/<code>pkexec</code> rather than browser password forms.
  </div>

  <div class="panel" id="hwPanel">
    <strong>Detected Hardware &amp; Environment:</strong>
    <div id="hwSummary" class="muted">Probing hardware...</div>
    <div id="hwWarnings" class="warn-text"></div>
  </div>

  <div class="cards" id="backendCards">
    <div class="card active" data-backend="ollama">
      <h3>Local Ollama</h3>
      <p>US/EU open-weight models sized by GPU VRAM (8 GB, 16 GB, 24 GB, 80 GB+) with Modelfile + compaction tuning.</p>
    </div>
    <div class="card" data-backend="bedrock">
      <h3>AWS Bedrock</h3>
      <p>Native Claude via Bedrock or non-Claude US/EU models via local loopback LiteLLM proxy. SSO or Secrets Manager.</p>
    </div>
    <div class="card" data-backend="airgap">
      <h3>Airgap Offline</h3>
      <p>Zero network calls. Uses pre-staged protocol-sift repo, Claude binary, Ollama binary, and local models dir.</p>
    </div>
  </div>

  <div class="panel" id="secOllama">
    <div class="grid2">
      <div class="row">
        <label for="ollamaModel">Local Model (US/EU catalog)</label>
        <select id="ollamaModel"></select>
      </div>
      <div class="row">
        <label for="ollamaCtx">Context Window (OLLAMA_CTX)</label>
        <select id="ollamaCtx">
          <option value="">Auto (from GPU VRAM / RAM)</option>
          <option value="16384">16384 (8 GB GPU / llama3.1:8b)</option>
          <option value="32768">32768 (8 GB gemma3:4b / 16 GB / 24 GB 3090 Ti)</option>
          <option value="49152">49152 (24 GB headless / tuned)</option>
          <option value="65536">65536 (24 GB+ / 32 GB+)</option>
          <option value="131072">131072 (80 GB+)</option>
        </select>
      </div>
    </div>
    <div id="ollamaPrereq" class="warn-text"></div>
  </div>

  <div class="panel hidden" id="secBedrock">
    <div class="grid2">
      <div class="row">
        <label for="bedrockRegion">AWS Region</label>
        <input type="text" id="bedrockRegion" value="us-east-1" />
      </div>
      <div class="row">
        <label for="bedrockCredMode">Credential Mode</label>
        <select id="bedrockCredMode">
          <option value="aws-sso">AWS SSO / IAM Identity Center</option>
          <option value="secrets-manager">AWS Secrets Manager (psift-key)</option>
          <option value="env">Ambient IAM Role / STS Env Vars</option>
        </select>
      </div>
      <div class="row" id="rowAwsProfile">
        <label for="awsProfile">AWS Profile (optional)</label>
        <input type="text" id="awsProfile" placeholder="e.g. dfir-sso" />
      </div>
      <div class="row hidden" id="rowSecretId">
        <label for="secretId">Secrets Manager Secret ID / ARN</label>
        <input type="text" id="secretId" placeholder="e.g. prod/psift/bedrock-creds" />
      </div>
    </div>
    <div class="row">
      <label for="bedrockModel">Bedrock Model ID / Inference Profile</label>
      <div style="display:flex; gap:8px;">
        <input type="text" id="bedrockModel" value="us.anthropic.claude-sonnet-4-20250514-v1:0" />
        <button type="button" id="btnDiscover">Discover Models</button>
      </div>
      <select id="bedrockDiscovered" class="hidden" style="margin-top:8px;"></select>
    </div>
  </div>

  <div class="panel hidden" id="secAirgap">
    <div class="grid2">
      <div class="row">
        <label for="airgapRepo">Local protocol-sift Repo Directory</label>
        <input type="text" id="airgapRepo" placeholder="/opt/airgap/protocol-sift" />
      </div>
      <div class="row">
        <label for="airgapClaude">Offline Claude Binary Path</label>
        <input type="text" id="airgapClaude" placeholder="/opt/airgap/claude" />
      </div>
      <div class="row">
        <label for="airgapModels">Offline OLLAMA_MODELS Directory</label>
        <input type="text" id="airgapModels" placeholder="/opt/airgap/ollama-models" />
      </div>
      <div class="row">
        <label for="airgapOllama">Offline Ollama Binary / .tar.gz (optional)</label>
        <input type="text" id="airgapOllama" placeholder="/opt/airgap/ollama-linux-amd64.tgz" />
      </div>
      <div class="row">
        <label for="airgapModelTag">Pre-staged Model Tag</label>
        <input type="text" id="airgapModelTag" placeholder="gpt-oss:20b" />
      </div>
      <div class="row">
        <label for="airgapCtx">Context Window (OLLAMA_CTX)</label>
        <input type="number" id="airgapCtx" placeholder="32768" />
      </div>
    </div>
    <button type="button" id="btnCheckPaths">Verify Local Paths</button>
    <div id="pathResults" class="muted" style="margin-top:8px;"></div>
  </div>

  <div class="panel">
    <div class="grid2">
      <div class="row">
        <label for="permProfile">Permission Profile</label>
        <select id="permProfile">
          <option value="upstream">Upstream protocol-sift (keeps Bash(*))</option>
          <option value="dfir-safe">DFIR-Safe Profile (deny disk wipes/rw mounts, confirm writes)</option>
        </select>
      </div>
      <div class="row">
        <label for="repoSource">Local protocol-sift Source (optional for online modes)</label>
        <input type="text" id="repoSource" placeholder="Leave blank to shallow-clone from GitHub" />
      </div>
    </div>
    <div class="checks">
      <label><input type="checkbox" id="chkFrontmatter" checked /> Inject Agent Skills YAML frontmatter (agentskills.io)</label>
      <label><input type="checkbox" id="chkAllowAny" /> Allow non-US/EU providers (ALLOW_ANY_PROVIDER=1)</label>
    </div>
    <div class="actions">
      <button type="button" class="primary" id="btnInstall">Run Install</button>
      <button type="button" id="btnShowCmd">Show Equivalent Command</button>
    </div>
  </div>

  <div class="panel hidden" id="cmdPanel">
    <strong>Equivalent CLI Command</strong>
    <pre id="cmdOutput"></pre>
  </div>

  <div class="panel">
    <strong>Install Log</strong>
    <pre id="logOutput">Ready.</pre>
  </div>
</div>

<script>
const CSRF_TOKEN = {token_json};
let currentBackend = "ollama";

function headers() {{
  const h = {{ "Content-Type": "application/json" }};
  if (CSRF_TOKEN) h["X-PSIFT-Token"] = CSRF_TOKEN;
  return h;
}}

function selectBackend(b) {{
  currentBackend = b;
  document.querySelectorAll(".card").forEach(c => c.classList.toggle("active", c.dataset.backend === b));
  document.getElementById("secOllama").classList.toggle("hidden", b !== "ollama");
  document.getElementById("secBedrock").classList.toggle("hidden", b !== "bedrock");
  document.getElementById("secAirgap").classList.toggle("hidden", b !== "airgap");
}}

document.querySelectorAll(".card").forEach(c => {{
  c.addEventListener("click", () => selectBackend(c.dataset.backend));
}});

document.getElementById("bedrockCredMode").addEventListener("change", (e) => {{
  const m = e.target.value;
  document.getElementById("rowAwsProfile").classList.toggle("hidden", m === "env");
  document.getElementById("rowSecretId").classList.toggle("hidden", m !== "secrets-manager");
}});

function collectPayload() {{
  const payload = {{
    backend: currentBackend,
    permission_profile: document.getElementById("permProfile").value,
    skills_frontmatter: document.getElementById("chkFrontmatter").checked,
    allow_any_provider: document.getElementById("chkAllowAny").checked,
    repo_source: document.getElementById("repoSource").value.trim(),
  }};
  if (currentBackend === "ollama") {{
    payload.model = document.getElementById("ollamaModel").value;
    const ctx = document.getElementById("ollamaCtx").value;
    if (ctx) payload.context_window = parseInt(ctx, 10);
    payload.credential_mode = "none";
  }} else if (currentBackend === "bedrock") {{
    payload.region = document.getElementById("bedrockRegion").value.trim();
    payload.credential_mode = document.getElementById("bedrockCredMode").value;
    payload.aws_profile = document.getElementById("awsProfile").value.trim();
    payload.secret_id = document.getElementById("secretId").value.trim();
    payload.model = document.getElementById("bedrockModel").value.trim();
  }} else if (currentBackend === "airgap") {{
    payload.credential_mode = "none";
    payload.repo_source = document.getElementById("airgapRepo").value.trim();
    payload.airgap_claude_bin = document.getElementById("airgapClaude").value.trim();
    payload.airgap_models_dir = document.getElementById("airgapModels").value.trim();
    payload.airgap_ollama_archive = document.getElementById("airgapOllama").value.trim();
    payload.model = document.getElementById("airgapModelTag").value.trim();
    const ctx = document.getElementById("airgapCtx").value.trim();
    if (ctx) payload.context_window = parseInt(ctx, 10);
  }}
  return payload;
}}

async function init() {{
  const res = await fetch("/api/state");
  const data = await res.json();
  const hw = data.hardware;
  const gpuTxt = hw.gpus.length ? hw.gpus.map(g => `${{g.name}} (${{g.vram_gb}} GB)`).join(", ") : "None (CPU fallback)";
  document.getElementById("hwSummary").textContent =
    `GPU: ${{gpuTxt}} | System RAM: ${{hw.system_ram_gb}} GB | WSL2: ${{hw.is_wsl2}} | systemd: ${{hw.has_systemd}}`;
  document.getElementById("hwWarnings").innerHTML = (hw.warnings || []).map(w => `<div>&#9888; ${{w}}</div>`).join("");

  const sel = document.getElementById("ollamaModel");
  sel.innerHTML = "";
  const autoOpt = document.createElement("option");
  autoOpt.value = "";
  autoOpt.textContent = "Auto-select for detected hardware";
  sel.appendChild(autoOpt);
  for (const m of data.models || []) {{
    const opt = document.createElement("option");
    opt.value = m.tag;
    const fitTag = m.fits_detected_hardware ? "fits" : "needs " + m.min_vram_gb + " GB";
    opt.textContent = `${{m.tag}} (${{m.vendor}} / ${{m.origin}}, ${{fitTag}})`;
    sel.appendChild(opt);
  }}
  if (!data.ollama_installed) {{
    document.getElementById("ollamaPrereq").textContent =
      "Ollama is not installed yet. Run in a terminal first: curl -fsSL https://ollama.com/install.sh | sh";
  }}
}}

document.getElementById("btnDiscover").addEventListener("click", async () => {{
  const res = await fetch("/api/bedrock/discover", {{
    method: "POST", headers: headers(),
    body: JSON.stringify({{
      region: document.getElementById("bedrockRegion").value.trim(),
      aws_profile: document.getElementById("awsProfile").value.trim(),
      allow_any_provider: document.getElementById("chkAllowAny").checked,
    }})
  }});
  const data = await res.json();
  const sel = document.getElementById("bedrockDiscovered");
  if (!data.ok) {{
    document.getElementById("logOutput").textContent = "Discovery error: " + data.error;
    return;
  }}
  sel.innerHTML = "";
  for (const m of data.models || []) {{
    const o = document.createElement("option");
    o.value = m.model_id;
    o.textContent = `${{m.model_id}} [${{m.provider}}]${{m.requires_litellm ? " (via LiteLLM)" : " (native)"}}`;
    sel.appendChild(o);
  }}
  sel.classList.remove("hidden");
  sel.onchange = () => {{ document.getElementById("bedrockModel").value = sel.value; }};
  if (sel.options.length) document.getElementById("bedrockModel").value = sel.options[0].value;
}});

document.getElementById("btnCheckPaths").addEventListener("click", async () => {{
  const res = await fetch("/api/paths/check", {{
    method: "POST", headers: headers(),
    body: JSON.stringify({{
      paths: {{
        repo: document.getElementById("airgapRepo").value.trim(),
        claude: document.getElementById("airgapClaude").value.trim(),
        models: document.getElementById("airgapModels").value.trim(),
        ollama: document.getElementById("airgapOllama").value.trim(),
      }}
    }})
  }});
  const data = await res.json();
  const lines = Object.entries(data.results || {{}}).map(([k, v]) => `${{k}}: ${{v.exists ? "OK" : "MISSING"}} (${{v.path || "unset"}})`);
  document.getElementById("pathResults").textContent = lines.join(" | ");
}});

document.getElementById("btnShowCmd").addEventListener("click", async () => {{
  const res = await fetch("/api/preview-command", {{
    method: "POST", headers: headers(), body: JSON.stringify(collectPayload())
  }});
  const data = await res.json();
  document.getElementById("cmdPanel").classList.remove("hidden");
  document.getElementById("cmdOutput").textContent = data.ok ? data.command : ("Validation error: " + data.error);
}});

document.getElementById("btnInstall").addEventListener("click", async () => {{
  const btn = document.getElementById("btnInstall");
  const logEl = document.getElementById("logOutput");
  btn.disabled = true;
  logEl.textContent = "Starting installation...";
  try {{
    const res = await fetch("/api/install", {{
      method: "POST", headers: headers(), body: JSON.stringify(collectPayload())
    }});
    const data = await res.json();
    if (!data.ok) {{
      logEl.textContent = "Validation/Install error: " + data.error;
      return;
    }}
    while (true) {{
      const jr = await fetch("/api/jobs/" + data.job_id);
      const jd = await jr.json();
      logEl.textContent = (jd.logs || []).join("\\n") + (jd.error ? "\\nERROR: " + jd.error : "");
      if (jd.status !== "running") break;
      await new Promise(r => setTimeout(r, 400));
    }}
  }} finally {{
    btn.disabled = false;
  }}
}});

init();
</script>
</body>
</html>
"""
