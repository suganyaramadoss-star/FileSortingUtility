/* Frontend Explorer UI & API interactions for ContentSort */

const state = {
  sourceDirs: [],
  destinationRoot: "",
  inPlace: true,
  scanData: null,
  files: [],
  activeStrategy: "material_first",
  selectedFileId: null,
  expandedCurrent: new Set([""]),
  expandedSuggested: new Set([""]),
  dryPlan: null,
};

const $ = (id) => document.getElementById(id);

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  return `${(bytes / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function getFileIcon(ext) {
  const e = (ext || "").toLowerCase();
  if (e === ".pdf") return "📕";
  if ([".doc", ".docx", ".odt", ".rtf"].includes(e)) return "📘";
  if ([".ppt", ".pptx", ".odp", ".key"].includes(e)) return "📽️";
  if ([".xls", ".xlsx", ".csv", ".tsv", ".ods"].includes(e)) return "📊";
  if ([".txt", ".md", ".markdown", ".rst"].includes(e)) return "📝";
  if ([".epub", ".mobi"].includes(e)) return "📚";
  if ([".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".heic"].includes(e)) return "🖼️";
  if ([".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac"].includes(e)) return "🎵";
  if ([".mp4", ".mkv", ".avi", ".mov", ".webm"].includes(e)) return "🎬";
  if ([".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"].includes(e)) return "🗜️";
  if ([".exe", ".msi", ".msix", ".dmg", ".deb", ".iso"].includes(e)) return "⚙️";
  if ([".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".cs", ".go", ".rs", ".html", ".css", ".json", ".sql"].includes(e)) return "💻";
  return "📄";
}

async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(url, opts);
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function switchStep(step) {
  document.querySelectorAll(".step-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.step === step);
  });
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${step}`);
  });
  if (step === "history") {
    loadRuns();
    loadProfiles();
  }
  if (step === "apply") refreshDryRun();
}

function renderSourceList() {
  const list = $("source-list");
  if (!state.sourceDirs.length) {
    list.innerHTML = `<li class="muted sm">No source folders selected yet. Use Quick Add or Browse above.</li>`;
    return;
  }
  list.innerHTML = state.sourceDirs
    .map(
      (dir, idx) => `
      <li class="path-item">
        <span>📁 ${escapeHtml(dir)}</span>
        <button class="btn secondary sm" data-remove-src="${idx}">Remove</button>
      </li>`
    )
    .join("");
  list.querySelectorAll("[data-remove-src]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.sourceDirs.splice(Number(btn.dataset.removeSrc), 1);
      renderSourceList();
    });
  });
}

function addSourcePath(path) {
  const clean = (path || "").trim();
  if (!clean) return;
  if (!state.sourceDirs.some((d) => d.toLowerCase() === clean.toLowerCase())) {
    state.sourceDirs.push(clean);
    renderSourceList();
  }
}

async function initPresets() {
  try {
    const data = await api("/api/presets");
    if (!state.destinationRoot) {
      state.destinationRoot = data.default_destination;
      $("dest-input").value = state.destinationRoot;
    }
    const chips = $("preset-chips");
    chips.innerHTML = data.presets
      .map((p) => `<button class="chip" data-path="${escapeHtml(p.path)}">+ ${escapeHtml(p.label)}</button>`)
      .join("");
    chips.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => addSourcePath(chip.dataset.path));
    });
  } catch (err) {
    console.error("Failed loading presets", err);
  }
}

async function startScan() {
  const errBox = $("setup-error");
  errBox.classList.add("hidden");

  if (!state.sourceDirs.length) {
    errBox.textContent = "Please add at least one source folder to scan.";
    errBox.classList.remove("hidden");
    return;
  }

  const placeMode = document.querySelector('input[name="place-mode"]:checked').value;
  const inPlace = placeMode === "in_place";
  const analysisMode = document.querySelector('input[name="analysis-mode"]:checked').value;
  const maxRaw = $("opt-max-files").value.trim();
  const maxFiles = maxRaw ? Number(maxRaw) : null;

  state.inPlace = inPlace;
  state.destinationRoot = inPlace ? state.sourceDirs[0] : $("dest-input").value.trim();

  $("btn-start-scan").disabled = true;
  $("scan-progress").classList.remove("hidden");
  $("scan-status-text").textContent = "Discovering files…";
  $("scan-count-text").textContent = "0 files";

  try {
    const { job_id } = await api("/api/scan", "POST", {
      source_dirs: state.sourceDirs,
      destination_root: state.destinationRoot,
      in_place: inPlace,
      analysis_mode: analysisMode,
      detect_duplicates: $("opt-dups").checked,
      use_saved_profile: $("opt-use-profile").checked,
      recursive: $("opt-recursive").checked,
      include_hidden: $("opt-hidden").checked,
      max_files: maxFiles,
    });

    const poll = setInterval(async () => {
      try {
        const job = await api(`/api/scan/${job_id}`);
        $("scan-count-text").textContent = `${job.processed} files`;
        $("scan-status-text").textContent = `Analyzing: ${job.current_file}`;
        if (job.status === "completed") {
          clearInterval(poll);
          $("btn-start-scan").disabled = false;
          $("scan-progress").classList.add("hidden");
          loadScanResult(job.result);
          switchStep("review");
        } else if (job.status === "failed") {
          clearInterval(poll);
          $("btn-start-scan").disabled = false;
          $("scan-progress").classList.add("hidden");
          errBox.textContent = job.error || "Scan failed.";
          errBox.classList.remove("hidden");
        }
      } catch (e) {
        clearInterval(poll);
        $("btn-start-scan").disabled = false;
        $("scan-progress").classList.add("hidden");
        errBox.textContent = e.message;
        errBox.classList.remove("hidden");
      }
    }, 300);
  } catch (err) {
    $("btn-start-scan").disabled = false;
    $("scan-progress").classList.add("hidden");
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  }
}

function isFileMoving(f) {
  const cur = (f.current_rel_path || "").replace(/\\/g, "/").toLowerCase();
  const target = `${f.category}/${f.subgroup}/${f.name}`.replace(/\\/g, "/").toLowerCase();
  return !state.inPlace || cur !== target;
}

function getFilteredFiles() {
  const q = $("search-filter").value.trim().toLowerCase();
  const movesOnly = $("moves-only-filter").checked;
  const dupOnly = $("dup-only-filter").checked;

  return state.files.filter((f) => {
    if (movesOnly && !isFileMoving(f)) return false;
    if (dupOnly && !f.duplicate_of) return false;
    if (q) {
      const hay = `${f.name} ${f.current_folder} ${f.category} ${f.subgroup} ${(f.keywords || []).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function collectAllFolderPaths(files, mode) {
  const paths = new Set([""]);
  for (const f of files) {
    const parts = mode === "current"
      ? (f.current_rel_path || f.name).split(/[\\/]/).slice(0, -1)
      : [f.category, f.subgroup].filter(Boolean);
    let acc = "";
    for (const p of parts) {
      acc = acc ? `${acc}/${p}` : p;
      paths.add(acc);
    }
  }
  return paths;
}

function loadScanResult(result) {
  state.scanData = result;
  state.files = result.files || [];
  state.destinationRoot = result.destination_root;
  state.inPlace = Boolean(result.in_place);
  state.activeStrategy = result.active_strategy || "material_first";
  state.selectedFileId = state.files[0]?.id || null;

  // Auto-expand tree nicely if reasonable size, otherwise expand top level
  if (state.files.length <= 250) {
    state.expandedCurrent = collectAllFolderPaths(state.files, "current");
    state.expandedSuggested = collectAllFolderPaths(state.files, "suggested");
  } else {
    state.expandedCurrent = new Set([""]);
    state.expandedSuggested = new Set([""]);
    state.files.forEach((f) => state.expandedSuggested.add(f.category));
  }

  $("current-root-label").textContent = state.scanData.source_dirs?.[0] || "Source Folder";
  $("opt-cleanup-empty").checked = state.inPlace;
  $("nav-review").disabled = false;
  $("nav-apply").disabled = false;

  const warnBox = $("scan-warnings");
  if (result.warnings && result.warnings.length) {
    warnBox.textContent = result.warnings.join(" | ");
    warnBox.classList.remove("hidden");
  } else {
    warnBox.classList.add("hidden");
  }

  renderReviewAll();
}

async function switchStrategy(strategyKey) {
  if (!state.scanData || state.activeStrategy === strategyKey) return;
  try {
    const res = await api("/api/apply-strategy", "POST", {
      files: state.files,
      strategy: strategyKey,
      destination_root: state.destinationRoot,
      existing_inventory: state.scanData.existing_inventory || {},
    });
    state.activeStrategy = strategyKey;
    state.files = res.files;
    if (state.files.length <= 250) {
      state.expandedSuggested = collectAllFolderPaths(state.files, "suggested");
    } else {
      state.expandedSuggested = new Set([""]);
      state.files.forEach((f) => state.expandedSuggested.add(f.category));
    }
    renderReviewAll();
  } catch (err) {
    alert(`Could not switch strategy: ${err.message}`);
  }
}

function renderStatsAndStrategy() {
  const approvedCount = state.files.filter((f) => f.approved).length;
  const movingCount = state.files.filter((f) => f.approved && isFileMoving(f)).length;
  const dups = state.files.filter((f) => f.duplicate_of).length;
  const contentReads = state.scanData?.tier_counts?.content_inspection || 0;
  const prof = state.scanData?.applied_profile;

  $("review-stats").innerHTML = `
    <span class="stat-pill"><strong>${state.files.length}</strong>files scanned</span>
    <span class="stat-pill"><strong>${movingCount}</strong>moving</span>
    <span class="stat-pill"><strong>${approvedCount}</strong>approved</span>
    <span class="stat-pill"><strong>${contentReads}</strong>content-inspected</span>
    ${prof ? `<span class="stat-pill">🧠 <strong>${escapeHtml(prof.name)}</strong> (${prof.rules_applied_to_files} rules)</span>` : ""}
    ${dups ? `<span class="stat-pill"><strong>${dups}</strong>duplicates</span>` : ""}
    <span class="stat-pill"><strong>${formatBytes(state.scanData?.total_size || 0)}</strong>total</span>
  `;
  $("current-total-badge").textContent = `${state.files.length} files`;
  $("suggested-total-badge").textContent = `${approvedCount} approved`;

  const rec = state.scanData?.recommendation;
  if (!rec) return;
  $("strategy-reason").textContent = rec.reason;

  const cardsHtml = ["material_first", "subject_first"]
    .map((key) => {
      const s = rec.strategies[key];
      const isRec = rec.recommended_strategy === key;
      const isActive = state.activeStrategy === key;
      return `
        <div class="strategy-card ${isActive ? "active" : ""}" data-strat-key="${key}">
          <div class="strategy-card-head">
            <span>${escapeHtml(s.label)}</span>
            <div>
              ${isRec ? `<span class="badge ok">Recommended</span>` : ""}
              ${isActive ? `<span class="badge info">Active</span>` : ""}
            </div>
          </div>
          <div class="strategy-metrics">
            <span>📁 ${s.top_folder_count} top folders</span>
            <span>♻️ ${s.reused_count} reused</span>
            <span>✨ ${s.new_count} new</span>
            <span>📦 ${s.files_to_move} moved / ${s.already_in_place} kept</span>
          </div>
        </div>`;
    })
    .join("");

  const cardsEl = $("strategy-cards");
  cardsEl.innerHTML = cardsHtml;
  cardsEl.querySelectorAll("[data-strat-key]").forEach((card) => {
    card.addEventListener("click", () => switchStrategy(card.dataset.stratKey));
  });
}

// Build genuine nested File Explorer tree nodes
function buildExplorerTree(files, mode) {
  const root = { name: "", path: "", depth: 0, folders: new Map(), files: [], totalFiles: 0, reused: true, isTopLevel: false };

  for (const f of files) {
    const parts = mode === "current"
      ? (f.current_rel_path || f.name).split(/[\\/]/).slice(0, -1)
      : [f.category, f.subgroup].filter(Boolean);

    let node = root;
    node.totalFiles += 1;

    parts.forEach((part, idx) => {
      const childPath = node.path ? `${node.path}/${part}` : part;
      if (!node.folders.has(part)) {
        const reusedFlag = mode === "current"
          ? true
          : idx === 0
          ? Boolean(f.reuses_existing_top)
          : Boolean(f.reuses_existing_sub);
        node.folders.set(part, {
          name: part,
          path: childPath,
          depth: idx + 1,
          folders: new Map(),
          files: [],
          totalFiles: 0,
          reused: reusedFlag,
          isTopLevel: idx === 0,
        });
      }
      node = node.folders.get(part);
      node.totalFiles += 1;
      if (mode === "suggested") {
        if ((idx === 0 && f.reuses_existing_top) || (idx > 0 && f.reuses_existing_sub)) {
          node.reused = true;
        }
      }
    });
    node.files.push(f);
  }
  return root;
}

function getAllFilesUnder(node) {
  let all = [...node.files];
  for (const child of node.folders.values()) {
    all = all.concat(getAllFilesUnder(child));
  }
  return all;
}

function renderTreeNodeHtml(node, mode, expandedSet) {
  const sortedFolders = [...node.folders.values()].sort((a, b) => a.name.localeCompare(b.name));
  const sortedFiles = [...node.files].sort((a, b) => a.name.localeCompare(b.name));
  let html = "";

  for (const folder of sortedFolders) {
    const isExpanded = expandedSet.has(folder.path);
    const caret = isExpanded ? "▾" : "▸";
    const folderIcon = isExpanded ? "📂" : "📁";

    let rightExtras = `<span class="badge info">${folder.totalFiles}</span>`;
    let checkHtml = "";
    if (mode === "suggested") {
      const nodeFiles = getAllFilesUnder(folder);
      const checkedCnt = nodeFiles.filter((x) => x.approved).length;
      const allChecked = checkedCnt === nodeFiles.length && nodeFiles.length > 0;
      checkHtml = `<input type="checkbox" class="folder-check" data-folder-path="${escapeHtml(folder.path)}" ${allChecked ? "checked" : ""} />`;
      const originBadge = folder.reused ? `<span class="badge ok">Reused</span>` : `<span class="badge info">New</span>`;
      const renameBtn = `<button class="icon-btn" title="Rename folder" data-rename-path="${escapeHtml(folder.path)}" data-rename-depth="${folder.depth}">✎</button>`;
      rightExtras = `${originBadge} <span class="file-size-lbl">${folder.totalFiles}</span> ${renameBtn}`;
    }

    html += `
      <div class="tree-node">
        <div class="tree-row folder-row" data-toggle-folder="${escapeHtml(folder.path)}" data-mode="${mode}">
          <div class="tree-row-left">
            <span class="caret">${caret}</span>
            ${checkHtml}
            <span>${folderIcon}</span>
            <span class="node-name" title="${escapeHtml(folder.path)}">${escapeHtml(folder.name)}</span>
          </div>
          <div class="tree-row-right">${rightExtras}</div>
        </div>
        ${isExpanded ? `<div class="tree-children">${renderTreeNodeHtml(folder, mode, expandedSet)}</div>` : ""}
      </div>`;
  }

  for (const f of sortedFiles) {
    const selected = f.id === state.selectedFileId ? "selected" : "";
    const uncheckedClass = mode === "suggested" && !f.approved ? "unchecked" : "";
    const icon = getFileIcon(f.extension);
    const dupBadge = f.duplicate_of ? `<span class="badge warn">Dup</span>` : "";
    let statusBadge = "";
    let checkHtml = "";
    if (mode === "suggested") {
      checkHtml = `<input type="checkbox" class="file-check" data-file-check="${f.id}" ${f.approved ? "checked" : ""} />`;
      statusBadge = isFileMoving(f)
        ? `<span class="badge info" title="From: ${escapeHtml(f.current_folder)}">→ Move</span>`
        : `<span class="badge ok">Kept</span>`;
    }

    html += `
      <div class="tree-row file-row ${selected} ${uncheckedClass}" data-select-file="${f.id}" title="${escapeHtml(f.current_rel_path)}">
        <div class="tree-row-left">
          <span class="caret"></span>
          ${checkHtml}
          <span>${icon}</span>
          <span class="node-name">${escapeHtml(f.name)}</span>
        </div>
        <div class="tree-row-right">
          ${dupBadge}
          ${statusBadge}
          <span class="file-size-lbl">${formatBytes(f.size)}</span>
        </div>
      </div>`;
  }

  return html;
}

function expandPathToFile(file) {
  if (!file) return;
  const curParts = (file.current_rel_path || file.name).split(/[\\/]/).slice(0, -1);
  let acc = "";
  for (const p of curParts) {
    acc = acc ? `${acc}/${p}` : p;
    state.expandedCurrent.add(acc);
  }
  if (file.category) {
    state.expandedSuggested.add(file.category);
    if (file.subgroup) state.expandedSuggested.add(`${file.category}/${file.subgroup}`);
  }
}

function wireExplorerEvents(container, mode) {
  container.querySelectorAll("[data-toggle-folder]").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.tagName === "INPUT" || e.target.closest("[data-rename-path]")) return;
      const p = row.dataset.toggleFolder;
      const set = mode === "current" ? state.expandedCurrent : state.expandedSuggested;
      if (set.has(p)) set.delete(p);
      else set.add(p);
      renderExplorers();
    });
  });

  container.querySelectorAll("[data-select-file]").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.tagName === "INPUT") return;
      state.selectedFileId = row.dataset.selectFile;
      const file = state.files.find((f) => f.id === state.selectedFileId);
      expandPathToFile(file);
      renderExplorers();
      renderInspector();
      // Scroll selected item into view in the opposite explorer
      const otherId = mode === "current" ? "suggested-explorer" : "current-explorer";
      const match = $(otherId).querySelector(`[data-select-file="${state.selectedFileId}"]`);
      if (match) match.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  });

  if (mode === "suggested") {
    container.querySelectorAll(".file-check").forEach((chk) => {
      chk.addEventListener("change", () => {
        const f = state.files.find((x) => x.id === chk.dataset.fileCheck);
        if (f) {
          f.approved = chk.checked;
          renderStatsAndStrategy();
          renderExplorers();
        }
      });
    });

    container.querySelectorAll(".folder-check").forEach((chk) => {
      chk.addEventListener("change", () => {
        const fpath = chk.dataset.folderPath;
        const checked = chk.checked;
        state.files.forEach((f) => {
          const full = `${f.category}/${f.subgroup}`;
          if (f.category === fpath || full === fpath) {
            f.approved = checked;
          }
        });
        renderStatsAndStrategy();
        renderExplorers();
      });
    });

    container.querySelectorAll("[data-rename-path]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const oldPath = btn.dataset.renamePath;
        const depth = Number(btn.dataset.renameDepth);
        const parts = oldPath.split("/");
        const oldName = parts[parts.length - 1];
        const newName = prompt(`Rename folder "${oldName}" to:`, oldName);
        if (!newName || !newName.trim()) return;
        const clean = newName.trim();

        state.files.forEach((f) => {
          if (depth === 1 && f.category === oldName) {
            f.category = clean;
          } else if (depth === 2 && `${f.category}/${f.subgroup}` === oldPath) {
            f.subgroup = clean;
          }
        });
        state.expandedSuggested.add(depth === 1 ? clean : `${parts[0]}/${clean}`);
        renderReviewAll();
      });
    });
  }
}

function renderExplorers() {
  const visible = getFilteredFiles();

  const curTree = buildExplorerTree(visible, "current");
  const curEl = $("current-explorer");
  curEl.innerHTML = visible.length
    ? renderTreeNodeHtml(curTree, "current", state.expandedCurrent)
    : `<div class="muted sm" style="padding:12px;">No files match your filter.</div>`;
  wireExplorerEvents(curEl, "current");

  const sugTree = buildExplorerTree(visible, "suggested");
  const sugEl = $("suggested-explorer");
  sugEl.innerHTML = visible.length
    ? renderTreeNodeHtml(sugTree, "suggested", state.expandedSuggested)
    : `<div class="muted sm" style="padding:12px;">No files match your filter.</div>`;
  wireExplorerEvents(sugEl, "suggested");
}

function tierBadgeHtml(tier) {
  if (tier === "folder_context") return `<span class="badge ok">Folder</span>`;
  if (tier === "filename") return `<span class="badge info">Filename</span>`;
  return `<span class="badge warn">Content</span>`;
}

function renderInspector() {
  const file = state.files.find((f) => f.id === state.selectedFileId);
  if (!file) {
    $("inspector-empty").classList.remove("hidden");
    $("inspector-body").classList.add("hidden");
    return;
  }
  $("inspector-empty").classList.add("hidden");
  $("inspector-body").classList.remove("hidden");

  $("insp-icon").textContent = getFileIcon(file.extension);
  $("insp-name").textContent = file.name;
  $("insp-move-line").innerHTML = `From <code>${escapeHtml(file.current_folder)}</code> → To <code>${escapeHtml(file.category)}/${escapeHtml(file.subgroup)}</code>`;
  $("insp-reason").textContent = file.reason || "Classified automatically.";
  $("insp-cat").value = file.category;
  $("insp-sub").value = file.subgroup;
  $("insp-snippet").textContent = file.text_snippet || "(Resolved from folder/filename — file bytes did not need to be read)";

  const badges = [
    tierBadgeHtml(file.analysis_tier),
    `<span class="badge ok">${Math.round((file.confidence || 0) * 100)}%</span>`,
    `<span class="badge info">${formatBytes(file.size)}</span>`,
  ];
  if (file.duplicate_of) {
    badges.push(`<span class="badge warn">Duplicate of ${escapeHtml(file.duplicate_of)}</span>`);
  }
  $("insp-badges").innerHTML = badges.join("");

  $("insp-keywords").innerHTML = (file.keywords || [])
    .map((kw) => `<span class="chip">${escapeHtml(kw)}</span>`)
    .join("");
}

function renderReviewAll() {
  renderStatsAndStrategy();
  renderExplorers();
  renderInspector();
}

async function refreshDryRun() {
  const mode = document.querySelector('input[name="exec-mode"]:checked').value;
  const conflictPolicy = $("conflict-policy").value;
  $("exec-result").classList.add("hidden");

  try {
    const plan = await api("/api/dry-run", "POST", {
      files: state.files,
      destination_root: state.destinationRoot,
      mode,
      conflict_policy: conflictPolicy,
    });
    state.dryPlan = plan;
    const c = plan.counts;
    const actionable = c.ready + c.conflict_rename + c.conflict_overwrite;
    $("btn-execute-plan").disabled = actionable === 0;

    $("dry-summary").innerHTML = `
      <span class="stat-pill"><strong>${c.total_approved}</strong>approved</span>
      <span class="stat-pill"><strong>${c.ready}</strong>ready to ${mode}</span>
      <span class="stat-pill"><strong>${c.conflict_rename}</strong>auto-renamed</span>
      <span class="stat-pill"><strong>${c.already_in_place}</strong>already in place</span>
      <span class="stat-pill"><strong>${formatBytes(plan.total_bytes)}</strong>volume</span>
    `;

    $("dry-tbody").innerHTML = plan.operations
      .slice(0, 500)
      .map((op) => {
        const stBadge =
          op.status === "ready"
            ? `<span class="badge ok">Ready</span>`
            : op.status === "already_in_place"
            ? `<span class="badge info">Kept</span>`
            : op.status === "conflict_rename"
            ? `<span class="badge warn">Rename</span>`
            : op.status === "conflict_overwrite"
            ? `<span class="badge danger">Overwrite</span>`
            : `<span class="badge info">${escapeHtml(op.status)}</span>`;
        const fname = op.source_path.split(/[\\/]/).pop();
        const srcParent = op.source_path.split(/[\\/]/).slice(-3, -1).join("/");
        const dstParent = op.resolved_target_path.split(/[\\/]/).slice(-3, -1).join("/");
        return `
          <tr>
            <td>${stBadge}</td>
            <td><strong>${escapeHtml(fname)}</strong></td>
            <td class="file-sub" title="${escapeHtml(op.source_path)}">📁 ${escapeHtml(srcParent)}</td>
            <td class="file-sub" title="${escapeHtml(op.resolved_target_path)}">📁 ${escapeHtml(dstParent)}</td>
          </tr>`;
      })
      .join("");
  } catch (err) {
    alert(err.message);
  }
}

async function executePlan() {
  const mode = document.querySelector('input[name="exec-mode"]:checked').value;
  const conflictPolicy = $("conflict-policy").value;
  const cleanupEmpty = $("opt-cleanup-empty").checked;
  const actionable =
    (state.dryPlan?.counts?.ready || 0) +
    (state.dryPlan?.counts?.conflict_rename || 0) +
    (state.dryPlan?.counts?.conflict_overwrite || 0);

  if (!confirm(`Proceed to ${mode.toUpperCase()} ${actionable} file(s) inside "${state.destinationRoot}"?\n\nAn Undo log will be saved automatically.`)) {
    return;
  }

  $("btn-execute-plan").disabled = true;
  try {
    const manifest = await api("/api/execute", "POST", {
      files: state.files,
      destination_root: state.destinationRoot,
      source_dirs: state.sourceDirs,
      active_strategy: state.activeStrategy,
      mode,
      conflict_policy: conflictPolicy,
      cleanup_empty_dirs: cleanupEmpty,
      save_profile: $("opt-save-profile").checked,
    });
    const box = $("exec-result");
    const profMsg = manifest.profile_saved ? " Saved folder rules to your profile for future scans." : "";
    box.innerHTML = `Completed <strong>${manifest.summary.done}</strong> file(s) (${manifest.summary.skipped} kept/skipped, ${manifest.summary.errors} errors). Run ID: <code>${escapeHtml(manifest.run_id)}</code>.${profMsg} You can undo this anytime in <strong>History &amp; Undo</strong>.`;
    box.classList.remove("hidden");
  } catch (err) {
    alert(`Execution failed: ${err.message}`);
    $("btn-execute-plan").disabled = false;
  }
}

async function loadRuns() {
  const list = $("runs-list");
  try {
    const { runs } = await api("/api/runs");
    if (!runs.length) {
      list.innerHTML = `<div class="muted">No reorganization runs executed yet.</div>`;
      return;
    }
    list.innerHTML = runs
      .map((r) => {
        const statusBadge = r.rolled_back
          ? `<span class="badge warn">Rolled Back (${escapeHtml(r.rolled_back_at)})</span>`
          : `<span class="badge ok">Active</span>`;
        return `
          <div class="run-item">
            <div>
              <div><strong>${escapeHtml(r.run_id)}</strong> • ${escapeHtml(r.mode.toUpperCase())} ${statusBadge}</div>
              <div class="muted sm">${escapeHtml(r.created_at)} • ${r.summary.done} moved/copied, ${r.summary.skipped} kept → ${escapeHtml(r.destination_root)}</div>
            </div>
            <div>
              ${r.rolled_back ? "" : `<button class="btn danger sm" data-undo-run="${escapeHtml(r.run_id)}">Undo Run</button>`}
            </div>
          </div>`;
      })
      .join("");

    list.querySelectorAll("[data-undo-run]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.undoRun;
        if (!confirm(`Undo run ${id} and restore files to their original folders?`)) return;
        try {
          const res = await api(`/api/runs/${id}/undo`, "POST", {});
          const alertBox = $("history-alert");
          alertBox.className = "alert success";
          alertBox.textContent = `Rolled back run ${id}: restored ${res.rollback_result.restored} file(s).` +
            (res.rollback_result.errors.length ? ` Warnings: ${res.rollback_result.errors.join("; ")}` : "");
          alertBox.classList.remove("hidden");
          loadRuns();
        } catch (err) {
          alert(`Undo failed: ${err.message}`);
        }
      });
    });
  } catch (err) {
    list.innerHTML = `<div class="alert error">${escapeHtml(err.message)}</div>`;
  }
}

async function saveCurrentProfile() {
  if (!state.sourceDirs.length || !state.files.length) return;
  const defaultName = state.scanData?.applied_profile?.name || state.sourceDirs[0].split(/[\\/]/).pop() || "My Profile";
  const name = prompt("Name for this saved organization profile:", defaultName);
  if (!name || !name.trim()) return;
  try {
    const res = await api("/api/profiles", "POST", {
      source_dirs: state.sourceDirs,
      files: state.files,
      active_strategy: state.activeStrategy,
      name: name.trim(),
    });
    const p = res.profile;
    const ruleCnt =
      Object.keys(p.folder_renames || {}).length +
      Object.keys(p.filename_rules || {}).length +
      (p.keyword_rules || []).length;
    alert(`Saved profile "${p.name}" (strategy: ${p.preferred_strategy}, ${ruleCnt} custom rule(s)). Future scans of these folders will apply it automatically.`);
  } catch (err) {
    alert(`Could not save profile: ${err.message}`);
  }
}

async function loadProfiles() {
  const list = $("profiles-list");
  try {
    const { profiles } = await api("/api/profiles");
    if (!profiles.length) {
      list.innerHTML = `<div class="muted">No saved profiles yet. Customize folders and click "💾 Save Rules as Profile" or execute a reorganization.</div>`;
      return;
    }
    list.innerHTML = profiles
      .map(
        (p) => `
        <div class="run-item">
          <div>
            <div><strong>🧠 ${escapeHtml(p.name)}</strong> <span class="badge info">${escapeHtml(p.preferred_strategy)}</span> <span class="badge ok">${p.rule_count} rule(s)</span></div>
            <div class="muted sm">Updated ${escapeHtml(p.updated_at)} • Folders: ${escapeHtml((p.source_dirs || []).join(", "))}</div>
          </div>
          <div>
            <button class="btn danger sm" data-del-profile="${escapeHtml(p.profile_id)}">Delete</button>
          </div>
        </div>`
      )
      .join("");

    list.querySelectorAll("[data-del-profile]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.delProfile;
        if (!confirm("Delete this saved organization profile?")) return;
        try {
          await api(`/api/profiles/${pid}`, "DELETE");
          loadProfiles();
        } catch (err) {
          alert(`Failed to delete profile: ${err.message}`);
        }
      });
    });
  } catch (err) {
    list.innerHTML = `<div class="alert error">${escapeHtml(err.message)}</div>`;
  }
}

// In-browser Folder Picker Modal
const modalState = { currentPath: "", parentPath: null, onSelect: null };

async function loadModalPath(targetPath, fallbackOnError = false) {
  $("modal-error").classList.add("hidden");
  try {
    const qs = targetPath ? `?path=${encodeURIComponent(targetPath)}` : "";
    const data = await api(`/api/browse${qs}`);
    modalState.currentPath = data.current_path || "";
    modalState.parentPath = data.parent_path;

    $("modal-path-input").value = modalState.currentPath;
    $("btn-modal-up").disabled = data.is_root_list;
    $("btn-modal-select").disabled = !modalState.currentPath;
    $("btn-modal-mkdir").disabled = !modalState.currentPath;

    const shortcutsEl = $("modal-shortcut-chips");
    shortcutsEl.innerHTML = (data.shortcuts || [])
      .map((s) => `<button class="chip" data-jump="${escapeHtml(s.path)}">${escapeHtml(s.label)}</button>`)
      .join("");
    shortcutsEl.querySelectorAll("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => loadModalPath(btn.dataset.jump));
    });

    const listEl = $("modal-dir-list");
    if (!data.directories.length) {
      listEl.innerHTML = `<div class="muted sm" style="padding:12px;">No subfolders inside this directory${data.file_count ? ` (${data.file_count} file(s) here)` : ""}.</div>`;
      return;
    }

    listEl.innerHTML = data.directories
      .map(
        (d) => `
        <div class="modal-dir-row" data-open-dir="${escapeHtml(d.path)}">
          <span>📁 ${escapeHtml(d.name)}</span>
          <button class="btn secondary sm" data-pick-dir="${escapeHtml(d.path)}">Select</button>
        </div>`
      )
      .join("");

    listEl.querySelectorAll("[data-open-dir]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("[data-pick-dir]")) return;
        loadModalPath(row.dataset.openDir);
      });
    });

    listEl.querySelectorAll("[data-pick-dir]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const chosen = btn.dataset.pickDir;
        closeFolderModal();
        if (modalState.onSelect) modalState.onSelect(chosen);
      });
    });
  } catch (err) {
    if (fallbackOnError && targetPath) return loadModalPath("", false);
    $("modal-error").textContent = err.message;
    $("modal-error").classList.remove("hidden");
  }
}

function openFolderModal(title, initialPath, onSelect) {
  $("modal-title").textContent = title;
  modalState.onSelect = onSelect;
  $("folder-modal").classList.remove("hidden");
  loadModalPath(initialPath || "", true);
}

function closeFolderModal() {
  $("folder-modal").classList.add("hidden");
  modalState.onSelect = null;
}

$("btn-modal-close").addEventListener("click", closeFolderModal);
$("btn-modal-cancel").addEventListener("click", closeFolderModal);
$("btn-modal-drives").addEventListener("click", () => loadModalPath(""));
$("btn-modal-up").addEventListener("click", () => loadModalPath(modalState.parentPath || ""));
$("btn-modal-go").addEventListener("click", () => loadModalPath($("modal-path-input").value.trim()));
$("modal-path-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") loadModalPath($("modal-path-input").value.trim());
});
$("btn-modal-select").addEventListener("click", () => {
  if (!modalState.currentPath) return;
  const cb = modalState.onSelect;
  const chosen = modalState.currentPath;
  closeFolderModal();
  if (cb) cb(chosen);
});
$("btn-modal-mkdir").addEventListener("click", async () => {
  if (!modalState.currentPath) return;
  const name = prompt(`Create new folder inside "${modalState.currentPath}":`);
  if (!name || !name.trim()) return;
  try {
    const res = await api("/api/mkdir", "POST", { parent: modalState.currentPath, name: name.trim() });
    await loadModalPath(res.path);
  } catch (err) {
    $("modal-error").textContent = err.message;
    $("modal-error").classList.remove("hidden");
  }
});

// Wire page events
document.querySelectorAll('input[name="place-mode"]').forEach((r) => {
  r.addEventListener("change", () => {
    const sep = document.querySelector('input[name="place-mode"]:checked').value === "separate";
    $("dest-field-wrap").classList.toggle("hidden", !sep);
  });
});

document.querySelectorAll(".step-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!btn.disabled) switchStep(btn.dataset.step);
  });
});

$("btn-add-source").addEventListener("click", () => {
  addSourcePath($("source-input").value);
  $("source-input").value = "";
});

$("btn-browse-source").addEventListener("click", () => {
  openFolderModal("Select Source Folder to Organize", state.sourceDirs[0] || "", (path) => addSourcePath(path));
});

$("btn-browse-dest").addEventListener("click", () => {
  openFolderModal("Select Separate Destination Folder", $("dest-input").value.trim(), (path) => {
    $("dest-input").value = path;
    state.destinationRoot = path;
  });
});

$("btn-start-scan").addEventListener("click", startScan);
$("search-filter").addEventListener("input", renderExplorers);
$("moves-only-filter").addEventListener("change", renderExplorers);
$("dup-only-filter").addEventListener("change", renderExplorers);

$("btn-expand-all").addEventListener("click", () => {
  const vis = getFilteredFiles();
  state.expandedCurrent = collectAllFolderPaths(vis, "current");
  state.expandedSuggested = collectAllFolderPaths(vis, "suggested");
  renderExplorers();
});

$("btn-collapse-all").addEventListener("click", () => {
  state.expandedCurrent = new Set([""]);
  state.expandedSuggested = new Set([""]);
  renderExplorers();
});

$("btn-approve-all").addEventListener("click", () => {
  getFilteredFiles().forEach((f) => (f.approved = true));
  renderReviewAll();
});

$("btn-uncheck-dups").addEventListener("click", () => {
  state.files.forEach((f) => {
    if (f.duplicate_of) f.approved = false;
  });
  renderReviewAll();
});

$("btn-save-insp-group").addEventListener("click", () => {
  const file = state.files.find((f) => f.id === state.selectedFileId);
  if (!file) return;
  if ($("insp-cat").value.trim()) file.category = $("insp-cat").value.trim();
  if ($("insp-sub").value.trim()) file.subgroup = $("insp-sub").value.trim();
  file.user_edited = true;
  expandPathToFile(file);
  renderReviewAll();
});

$("btn-save-profile").addEventListener("click", saveCurrentProfile);
$("btn-go-apply").addEventListener("click", () => switchStep("apply"));
$("btn-run-dry").addEventListener("click", refreshDryRun);
$("conflict-policy").addEventListener("change", refreshDryRun);
document.querySelectorAll('input[name="exec-mode"]').forEach((r) => r.addEventListener("change", refreshDryRun));
$("btn-execute-plan").addEventListener("click", executePlan);
$("btn-refresh-runs").addEventListener("click", loadRuns);
$("btn-refresh-profiles").addEventListener("click", loadProfiles);

renderSourceList();
initPresets();
