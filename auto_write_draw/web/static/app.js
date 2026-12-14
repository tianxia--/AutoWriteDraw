/* AutoWriteDraw Studio 前端逻辑 (v7) · 温暖手绘工作室交互体验 */
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

const STATUS_LABELS = {
  planned: '待配图',
  imaged: '已配图',
  annotated: '已标注',
  rendered: '已渲染',
};

const RENDER_PRESETS = {
  explainer: {
    draw_style: 'line-by-line',
    hand_preset: 'fineliner',
    wipe_angle_deg: 35,
    hand_angle_deg: 6,
    hand_scale: 0.58,
    hand_sway_deg: 4,
    ink_path_mode: 'skeleton',
    color_fill: 'contour-wipe',
    burn_subtitles: true,
    enable_pen_sfx: true,
  },
  picturebook: {
    draw_style: 'sketch-color',
    hand_preset: 'pencil',
    wipe_angle_deg: 35,
    hand_angle_deg: 8,
    hand_scale: 0.62,
    hand_sway_deg: 6,
    ink_path_mode: 'grid',
    color_fill: 'contour-wipe',
    burn_subtitles: false,
    enable_pen_sfx: true,
  },
  comic: {
    draw_style: 'sketch-color',
    hand_preset: 'fineliner',
    wipe_angle_deg: 45,
    hand_angle_deg: 10,
    hand_scale: 0.60,
    hand_sway_deg: 7,
    ink_path_mode: 'grid',
    color_fill: 'contour-wipe',
    burn_subtitles: false,
    enable_pen_sfx: true,
  },
  minimal: {
    draw_style: 'stroke-direct',
    hand_preset: 'procedural',
    wipe_angle_deg: 0,
    hand_angle_deg: 0,
    hand_scale: 0.55,
    hand_sway_deg: 3,
    ink_path_mode: 'grid',
    color_fill: 'brush',
    burn_subtitles: true,
    enable_pen_sfx: true,
  },
};

const state = {
  project: null,
  selectedStyle: 'FB-001',
  stylesById: {},
  jobActive: false,
  pollTimer: null,
  elapsedTimer: null,
  jobStartMs: 0,
  lastPartialRefreshMs: 0,
  lightbox: { mode: null, sceneIdx: -1 },
  ed: {
    sceneIdx: 0,
    cfg: null,
    img: null,
    paper: '#f6f1e3',
    time: 0,
    sel: 0,
    playing: false,
    lastTs: 0,
    showOverlay: true,
    dirty: false,
    drag: null,
    drawNew: null,
    dragRow: -1,
  },
};

const edCanvas = $('edCanvas');
const edCtx = edCanvas.getContext('2d');
const maskCanvas = document.createElement('canvas');
const maskCtx = maskCanvas.getContext('2d');
const handImg = new Image();
handImg.src = '/assets/drawing-hand.png';

// ==================== 工具函数 ====================
let toastTimer = null;
function toast(msg, isErr = false) {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isErr ? 4200 : 2800);
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function fmtElapsed(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const mm = String(Math.floor(s / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

async function apiJson(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `请求失败 (${res.status})`);
  return data;
}

function activeTabName() {
  const active = document.querySelector('.step-tab.active');
  return active ? active.dataset.tab : 'setup';
}

function switchTab(name) {
  document.querySelectorAll('.step-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === `tab-${name}`));
  if (name === 'storyboard') renderStoryboard();
  if (name === 'editor' && state.project) loadEditorScene(state.ed.sceneIdx, true);
  if (name === 'export') syncExportTab();
}

document.querySelectorAll('.step-tab').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});
$('brandHome').addEventListener('click', () => switchTab('setup'));
$('sbGoSetupBtn').addEventListener('click', () => switchTab('setup'));

function updateStepBadges() {
  const p = state.project;
  const sbPill = $('stepBadgeStoryboard');
  const exPill = $('stepBadgeExport');
  if (!p || !p.scenes?.length) {
    sbPill.classList.add('hidden');
    exPill.classList.add('hidden');
    return;
  }
  const total = p.scenes.length;
  const imaged = p.scenes.filter(s => !!s.imageFile).length;
  sbPill.textContent = `${imaged}/${total}`;
  sbPill.className = 'step-pill' + (imaged < total ? ' partial' : '');

  if (p.finalVideoFile) {
    exPill.textContent = '已成片';
    exPill.className = 'step-pill';
  } else {
    exPill.classList.add('hidden');
  }
}

// ==================== 1. 风格画廊与创建表单 ====================
async function loadCatalog() {
  const [colors, layouts] = await Promise.all([
    apiJson('/api/catalog/colors'),
    apiJson('/api/catalog/layouts?limit=120'),
  ]);
  $('inColorId').innerHTML = '<option value="">沿用画风默认配色</option>' +
    colors.items.map(c => `<option value="${c.id}">${c.id} · ${escapeHtml(c.name_zh)} (${escapeHtml(c.name_en)})</option>`).join('');
  $('inLayoutId').innerHTML = '<option value="">自由白板构图</option>' +
    layouts.items.map(l => `<option value="${l.id}">${l.id} · ${escapeHtml(l.name)}</option>`).join('');
  await refreshStyles();
}

function updateSelectedStyleBar(styleObj) {
  $('inStyleId').value = state.selectedStyle;
  $('selectedStyleLabel').textContent = state.selectedStyle;
  const sub = $('selectedStyleSub');
  const thumb = $('selectedStyleThumb');
  if (styleObj) {
    sub.textContent = ` · ${styleObj.generation_name || ''}`;
    if (styleObj.previewUrl) {
      thumb.src = styleObj.previewUrl;
      thumb.classList.remove('hidden');
    } else {
      thumb.classList.add('hidden');
    }
  }
}

async function refreshStyles() {
  const q = encodeURIComponent($('styleSearch').value.trim());
  const g = encodeURIComponent($('styleGroupFilter').value);
  const tier = encodeURIComponent($('styleTierFilter').value);
  const data = await apiJson(`/api/catalog/styles?q=${q}&group=${g}&min_tier=${tier}&limit=120`);
  $('styleTotal').textContent = `（共 ${data.total} 种，当前展示 ${data.items.length} 种）`;
  data.items.forEach(s => { state.stylesById[s.number] = s; });

  const grid = $('styleGrid');
  grid.innerHTML = data.items.map(s => `
    <div class="style-item ${s.number === state.selectedStyle ? 'selected' : ''}" data-id="${s.number}">
      <button type="button" class="style-zoom-btn" data-zoom="${s.number}" title="放大预览画风参考图">⤢</button>
      ${s.previewUrl ? `<img class="style-thumb" loading="lazy" src="${s.previewUrl}" alt="${escapeHtml(s.number)}">` : '<div class="style-thumb"></div>'}
      <div class="style-meta">
        <div class="style-top">
          <span>${escapeHtml(s.number)}</span>
          <span class="tier-pill tier-${s.whiteboard_tier}">${s.whiteboard_tier} 级</span>
        </div>
        <div class="style-name" title="${escapeHtml(s.generation_name)}">${escapeHtml(s.generation_name)}</div>
        <div class="style-ref" title="${escapeHtml(s.reference)}">${escapeHtml(s.reference)}</div>
      </div>
    </div>
  `).join('');

  grid.querySelectorAll('.style-item').forEach(card => {
    card.addEventListener('click', ev => {
      if (ev.target.closest('.style-zoom-btn')) return;
      state.selectedStyle = card.dataset.id;
      updateSelectedStyleBar(state.stylesById[state.selectedStyle]);
      grid.querySelectorAll('.style-item').forEach(x => x.classList.toggle('selected', x.dataset.id === state.selectedStyle));
    });
  });

  grid.querySelectorAll('.style-zoom-btn').forEach(btn => {
    btn.addEventListener('click', ev => {
      ev.stopPropagation();
      const s = state.stylesById[btn.dataset.zoom];
      if (s && s.previewUrl) {
        openLightbox({
          mode: 'style',
          title: `${s.number} · ${s.generation_name}`,
          imgUrl: s.previewUrl,
          caption: `${s.whiteboard_tier} 级白板适配 · 参考风格：${s.reference || '—'} · ${s.traits || ''}`,
        });
      }
    });
  });

  if (state.stylesById[state.selectedStyle]) {
    updateSelectedStyleBar(state.stylesById[state.selectedStyle]);
  }
}

$('styleSearch').addEventListener('input', refreshStyles);
$('styleGroupFilter').addEventListener('change', refreshStyles);
$('styleTierFilter').addEventListener('change', refreshStyles);

function updateOriginalBookHint() {
  const isOriginalBook = $('inSourceMode').value === 'book' && $('inBookMode').value === 'original';
  $('originalBookHint').classList.toggle('hidden', !isOriginalBook);
}

function setSourceMode(mode) {
  $('inSourceMode').value = mode;
  document.querySelectorAll('#sourceModeTabs .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === mode);
  });
  $('bookBox').classList.toggle('hidden', mode !== 'book');
  $('scriptBox').classList.toggle('hidden', mode !== 'script');
  $('filesBox').classList.toggle('hidden', mode !== 'files');
  updateOriginalBookHint();
}

document.querySelectorAll('#sourceModeTabs .seg-btn').forEach(btn => {
  btn.addEventListener('click', () => setSourceMode(btn.dataset.mode));
});
$('inBookMode').addEventListener('change', updateOriginalBookHint);

// 配音音色预设切换
$('inTtsVoicePreset').addEventListener('change', e => {
  const v = e.target.value;
  if (v === '__custom__') {
    $('customVoiceWrap').classList.remove('hidden');
    $('inTtsVoice').focus();
  } else {
    $('customVoiceWrap').classList.add('hidden');
    $('inTtsVoice').value = v;
  }
});

// 拖放文件上传区交互
function bindDropzone(zoneId, inputId, summaryId, defaultText) {
  const zone = $(zoneId);
  const input = $(inputId);
  const summary = $(summaryId);
  if (!zone || !input) return;

  const updateSummary = () => {
    const files = input.files;
    if (!files || !files.length) {
      zone.classList.remove('has-files');
      summary.textContent = defaultText;
      return;
    }
    zone.classList.add('has-files');
    summary.textContent = files.length === 1
      ? `已选：${files[0].name}`
      : `已选 ${files.length} 个文件（${files[0].name} 等）`;
    // 如果项目标题还为空，自动填入文件名
    if (inputId === 'inBookFiles' && !$('inTitle').value.trim()) {
      $('inTitle').value = files[0].name.replace(/\.[^.]+$/, '');
    }
  };

  input.addEventListener('change', updateSummary);
  ['dragenter', 'dragover'].forEach(ev => {
    zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.add('dragover'); });
  });
  ['dragleave', 'drop'].forEach(ev => {
    zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.remove('dragover'); });
  });
  zone.addEventListener('drop', e => {
    if (e.dataTransfer?.files?.length) {
      input.files = e.dataTransfer.files;
      updateSummary();
    }
  });
}

bindDropzone('bookDropzone', 'inBookFiles', 'bookFileSummary', '支持整本儿童绘本、漫画书或多选书页图');
bindDropzone('audioDropzone', 'inAudioFile', 'audioFileSummary', '.mp3 / .wav');
bindDropzone('srtDropzone', 'inSrtFile', 'srtFileSummary', '.srt 时间轴');

// ==================== 2. 项目加载与创建 ====================
async function refreshProjectList(selectId = null) {
  const data = await apiJson('/api/projects');
  const picker = $('projectPicker');
  picker.innerHTML = '<option value="">切换已有项目…</option>' +
    data.items.map(p => `<option value="${p.projectId}">${escapeHtml(p.title)} (${p.sceneCount}幕${p.hasFinalVideo ? ' · 已成片' : ''})</option>`).join('');
  if (selectId) picker.value = selectId;
}

async function openProject(projectId, autoNavigate = false) {
  if (!projectId) return;
  state.project = await apiJson(`/api/projects/${encodeURIComponent(projectId)}`);
  $('projectPicker').value = projectId;
  if (state.ed.sceneIdx >= state.project.scenes.length) state.ed.sceneIdx = 0;
  updateStepBadges();
  renderStoryboard();
  syncExportTab();
  if (autoNavigate && activeTabName() === 'setup') {
    switchTab('storyboard');
  }
}

$('projectPicker').addEventListener('change', e => openProject(e.target.value, true));
$('refreshProjectsBtn').addEventListener('click', () => {
  refreshProjectList(state.project?.projectId);
  toast('项目列表已刷新');
});

// ==================== 3. 任务进度胶囊 + 耗时计时器 + 防重复点击 ====================
function setActionButtonsLocked(locked) {
  state.jobActive = locked;
  const ids = [
    'createAndRunBtn', 'btnGenAllImages', 'btnAutoAnnotateAll',
    'edAutoBtn', 'edRenderOneBtn', 'btnRenderAll', 'btnComposeFinal',
    'btnRenderAndCompose', 'btnRunRemaining',
  ];
  ids.forEach(id => { const el = $(id); if (el) el.disabled = locked; });
  const submitBtn = document.querySelector('#createProjectForm button[type="submit"]');
  if (submitBtn) submitBtn.disabled = locked;
  document.querySelectorAll('.btn-gen-one').forEach(b => { b.disabled = locked; });
}

function startElapsedTimer() {
  state.jobStartMs = Date.now();
  $('jobElapsed').textContent = '00:00';
  clearInterval(state.elapsedTimer);
  state.elapsedTimer = setInterval(() => {
    $('jobElapsed').textContent = fmtElapsed(Date.now() - state.jobStartMs);
  }, 500);
}

function stopElapsedTimer() {
  clearInterval(state.elapsedTimer);
  state.elapsedTimer = null;
}

function showImmediateLoading(message) {
  const banner = $('jobBanner');
  banner.className = 'job-banner';
  $('jobSpinner').classList.remove('hidden');
  $('jobCloseBtn').classList.add('hidden');
  $('jobBadge').className = 'badge';
  $('jobBadge').textContent = '处理中';
  $('jobMessage').textContent = message;
  $('jobPct').textContent = '…';
  const bar = $('jobProgressBar');
  bar.classList.add('indeterminate');
  bar.style.width = '38%';
  setActionButtonsLocked(true);
  startElapsedTimer();
}

function setBannerDone(message, isErr = false) {
  stopElapsedTimer();
  setActionButtonsLocked(false);
  const banner = $('jobBanner');
  banner.className = 'job-banner ' + (isErr ? 'is-failed' : 'is-done');
  $('jobSpinner').classList.add('hidden');
  $('jobCloseBtn').classList.remove('hidden');
  const bar = $('jobProgressBar');
  bar.classList.remove('indeterminate');
  bar.style.width = '100%';
  $('jobPct').textContent = isErr ? '失败' : '100%';
  $('jobBadge').className = 'badge ' + (isErr ? 'failed' : 'done');
  $('jobBadge').textContent = isErr ? '失败' : '已完成';
  $('jobMessage').textContent = message;
}

$('jobCloseBtn').addEventListener('click', () => $('jobBanner').classList.add('hidden'));

async function submitCreateProject(autoRunAll = false) {
  if (state.jobActive) return;
  const sourceMode = $('inSourceMode').value;

  if (sourceMode === 'book') {
    const files = $('inBookFiles').files;
    if (!files || !files.length) {
      toast('请先选择一本 PDF / CBZ / ZIP，或多选绘本/漫画书页图片', true);
      return;
    }
    const fd = new FormData();
    fd.append('title', $('inTitle').value.trim() || '未命名绘本故事');
    for (const f of files) fd.append('book_files', f);
    fd.append('book_type', $('inBookType').value);
    fd.append('book_mode', $('inBookMode').value);
    fd.append('reading_order', $('inReadingOrder').value);
    fd.append('split_spreads', String($('inSplitSpreads').checked));
    fd.append('narrator_style', $('inNarratorStyle').value);
    fd.append('multi_voice', String($('inMultiVoice').checked));
    fd.append('style_id', $('inStyleId').value.trim() || 'FB-001');
    fd.append('color_id', $('inColorId').value);
    fd.append('layout_id', $('inLayoutId').value);
    fd.append('aspect_ratio', $('inRatio').value);
    fd.append('image_provider', $('inProvider').value);
    fd.append('tts_provider', $('inBookTtsProvider').value);
    fd.append('tts_voice', $('inBookTtsVoice').value.trim() || 'zh-CN-XiaoxiaoNeural');
    fd.append('max_pages', $('inMaxPages').value || '0');
    fd.append('page_scripts_text', $('inBookPageScripts').value || '');
    fd.append('auto_run_all', String(autoRunAll));

    showImmediateLoading('正在上传绘本/漫画并启动拆页与配音…');
    try {
      const job = await apiJson('/api/projects/book', { method: 'POST', body: fd });
      startPollingJob(job.jobId, autoRunAll ? 'export' : 'storyboard');
    } catch (err) {
      setBannerDone(err.message, true);
      toast(err.message, true);
    }
    return;
  }

  const fd = new FormData();
  fd.append('title', $('inTitle').value.trim() || '未命名手绘视频');
  fd.append('style_id', $('inStyleId').value.trim() || 'FA-001');
  fd.append('color_id', $('inColorId').value);
  fd.append('layout_id', $('inLayoutId').value);
  fd.append('aspect_ratio', $('inRatio').value);
  fd.append('image_provider', $('inProvider').value);
  fd.append('target_sec', $('inTargetSec').value || '18');

  if (sourceMode === 'script') {
    const txt = $('inScript').value.trim();
    if (!txt) { toast('请输入口播文案，或切换到整书/上传音频模式', true); return; }
    const voice = $('inTtsVoicePreset').value === '__custom__'
      ? ($('inTtsVoice').value.trim() || 'zh-CN-YunxiNeural')
      : $('inTtsVoicePreset').value;
    fd.append('script_text', txt);
    fd.append('tts_provider', $('inTtsProvider').value);
    fd.append('tts_voice', voice);
  } else {
    const af = $('inAudioFile').files[0];
    const sf = $('inSrtFile').files[0];
    if (!af && !sf) { toast('请至少选择一个音频文件或 SRT 字幕文件', true); return; }
    if (af) fd.append('audio_file', af);
    if (sf) fd.append('srt_file', sf);
  }

  showImmediateLoading('正在合成口播配音、生成字幕并切分分镜（约 5～15 秒）…');
  try {
    const proj = await apiJson('/api/projects', { method: 'POST', body: fd });
    await refreshProjectList(proj.projectId);
    state.project = proj;
    updateStepBadges();
    renderStoryboard();
    toast(`项目创建成功，共切分 ${proj.scenes.length} 幕！`);
    if (autoRunAll) {
      switchTab('export');
      setActionButtonsLocked(false);
      await runJob('run-all', {
        render_options: collectRenderOptions(),
        compose_options: collectComposeOptions(),
      }, 'export');
    } else {
      setBannerDone(`项目创建成功，共切分 ${proj.scenes.length} 幕。`, false);
      switchTab('storyboard');
    }
  } catch (err) {
    setBannerDone(err.message, true);
    toast(err.message, true);
  }
}

$('createProjectForm').addEventListener('submit', e => { e.preventDefault(); submitCreateProject(false); });
$('createAndRunBtn').addEventListener('click', () => submitCreateProject(true));

async function runJob(action, body = {}, switchToTabOnDone = null) {
  if (state.jobActive) return;
  if (!state.project) { toast('请先选择或创建一个项目', true); return; }
  const pid = state.project.projectId;
  showImmediateLoading('正在启动后台任务…');
  try {
    const job = await apiJson(`/api/projects/${encodeURIComponent(pid)}/jobs/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    startPollingJob(job.jobId, switchToTabOnDone);
  } catch (err) {
    setBannerDone(err.message, true);
    toast(err.message, true);
  }
}

function startPollingJob(jobId, switchToTabOnDone = null) {
  clearInterval(state.pollTimer);
  state.lastPartialRefreshMs = Date.now();
  const bar = $('jobProgressBar');

  const poll = async () => {
    try {
      const job = await apiJson(`/api/jobs/${jobId}`);
      const pct = Math.round((job.progress || 0) * 100);
      $('jobMessage').textContent = job.message || job.stage || '执行中…';
      if (pct > 0 && pct < 100) {
        bar.classList.remove('indeterminate');
        bar.style.width = `${pct}%`;
        $('jobPct').textContent = `${pct}%`;
      } else if (job.status === 'running') {
        bar.classList.add('indeterminate');
        $('jobPct').textContent = pct > 0 ? `${pct}%` : '…';
      }

      // 批量生图/渲染期间，每 4 秒增量刷新一次页面缩略图，边出图边可见
      if (job.status === 'running' && job.projectId && Date.now() - state.lastPartialRefreshMs > 4500) {
        state.lastPartialRefreshMs = Date.now();
        if (activeTabName() === 'storyboard' && (job.action === 'images' || job.action === 'annotate' || job.action === 'render')) {
          try {
            state.project = await apiJson(`/api/projects/${encodeURIComponent(job.projectId)}`);
            updateStepBadges();
            renderStoryboard(true);
          } catch {}
        }
      }

      if (job.status === 'done' || job.status === 'failed') {
        clearInterval(state.pollTimer);
        if (job.status === 'done') {
          setBannerDone(job.message || '任务已完成', false);
          toast(job.message || '任务已完成');
          await refreshProjectList(job.projectId);
          await openProject(job.projectId, false);
          if (switchToTabOnDone) switchTab(switchToTabOnDone);
          else if (activeTabName() === 'editor') await loadEditorScene(state.ed.sceneIdx, true);
        } else {
          setBannerDone(job.error || job.message || '任务执行失败', true);
          toast('任务失败，请查看顶部横幅详情', true);
          if (job.projectId) {
            try { await openProject(job.projectId, false); } catch {}
          }
        }
      }
    } catch (err) {
      clearInterval(state.pollTimer);
      setBannerDone(err.message, true);
      toast(err.message, true);
    }
  };
  poll();
  state.pollTimer = setInterval(poll, 1000);
}

// ==================== 4. 分镜与配图（折叠提示词 + 音频试听 + 灯箱） ====================
function renderStoryboard(preserveDetails = false) {
  const p = state.project;
  if (!p) {
    $('sbEmptyState').classList.remove('hidden');
    $('sbContent').classList.add('hidden');
    return;
  }
  $('sbEmptyState').classList.add('hidden');
  $('sbContent').classList.remove('hidden');

  const openPrompts = new Set();
  if (preserveDetails) {
    document.querySelectorAll('.prompt-fold[open]').forEach(el => {
      const card = el.closest('.scene-card');
      if (card) openPrompts.add(card.dataset.scene);
    });
  }

  $('sbProjectTitle').textContent = p.title;
  $('sbStyleChip').textContent = `画风 ${p.styleId}${p.colorId ? ' · ' + p.colorId : ''}`;

  const total = p.scenes.length;
  const imaged = p.scenes.filter(s => !!s.imageFile).length;
  const annotated = p.scenes.filter(s => !!s.annotationFile).length;
  const rendered = p.scenes.filter(s => !!s.videoFile).length;
  $('sbStatsBar').innerHTML = `
    <span class="stat-chip">共 ${total} 幕 · ${(p.totalDurationMs / 1000).toFixed(1)}s</span>
    <span class="stat-chip ${imaged === total ? 'ok' : ''}">配图 ${imaged}/${total}</span>
    <span class="stat-chip ${annotated === total ? 'ok' : ''}">分区 ${annotated}/${total}</span>
    <span class="stat-chip ${rendered === total ? 'ok' : ''}">渲染 ${rendered}/${total}</span>
  `;

  $('btnGenAllImages').textContent = imaged < total
    ? `补齐剩余配图 (${total - imaged} 幕)`
    : '配图已齐全（可单幕重绘）';

  // 整片配音试听条
  const audioBar = $('sbAudioBar');
  const audioPlayer = $('sbAudioPlayer');
  if (p.audioFile) {
    const newSrc = `/projects-media/${p.projectId}/${p.audioFile}`;
    if (!audioPlayer.dataset.loadedSrc || audioPlayer.dataset.loadedSrc !== newSrc) {
      audioPlayer.src = newSrc;
      audioPlayer.dataset.loadedSrc = newSrc;
    }
    audioBar.classList.remove('hidden');
  } else {
    audioBar.classList.add('hidden');
  }

  const ts = Date.now();
  const container = $('sceneList');
  container.innerHTML = p.scenes.map((sc, idx) => {
    const imgUrl = sc.imageFile ? `/projects-media/${p.projectId}/${sc.imageFile}?t=${ts}` : '';
    const vidUrl = sc.videoFile ? `/projects-media/${p.projectId}/${sc.videoFile}?t=${ts}` : '';
    const stLabel = STATUS_LABELS[sc.status] || sc.status;
    const isOpen = openPrompts.has(sc.sceneId) ? 'open' : '';
    return `
      <div class="scene-card" data-scene="${sc.sceneId}" data-idx="${idx}">
        <div class="scene-preview" data-idx="${idx}" title="${imgUrl ? '点击查看大图' : '尚未配图'}">
          <span class="scene-status-pill st-${sc.status}">${stLabel}</span>
          ${imgUrl
            ? `<img src="${imgUrl}" alt="${sc.sceneId}" loading="lazy">`
            : `<div class="scene-empty-slot"><span>🖼️</span><span>尚未生成配图</span></div>`
          }
          ${vidUrl ? `<button type="button" class="scene-play-pill" data-vid="${vidUrl}" data-idx="${idx}">▶ 播本幕</button>` : ''}
        </div>
        <div class="scene-info">
          <div class="scene-head">
            <div class="scene-heading">
              <b>第 ${sc.sceneIndex} 幕</b>
              <span class="scene-time">${(sc.startMs / 1000).toFixed(1)}s – ${(sc.endMs / 1000).toFixed(1)}s（${(sc.sceneDurationMs / 1000).toFixed(1)}s）</span>
            </div>
            <div class="action-row">
              <button class="btn sm primary btn-gen-one" ${state.jobActive ? 'disabled' : ''}>${imgUrl ? '重绘本幕' : '生成本幕'}</button>
              <label class="btn sm" style="margin:0">换图<input type="file" accept="image/*" class="hidden inp-upload-img"></label>
              <button class="btn sm btn-edit-one" data-idx="${idx}">微调区域</button>
            </div>
          </div>
          <div class="scene-text">${escapeHtml(sc.text)}</div>
          <details class="prompt-fold" ${isOpen}>
            <summary>查看 / 编辑本幕生图提示词</summary>
            <textarea class="scene-prompt">${escapeHtml(sc.promptZh || '')}</textarea>
            <div class="action-row">
              <button type="button" class="btn sm btn-save-prompt">保存提示词</button>
            </div>
          </details>
        </div>
      </div>
    `;
  }).join('');

  container.querySelectorAll('.scene-card').forEach(card => {
    const sid = card.dataset.scene;
    const idx = +card.dataset.idx;
    const promptEl = card.querySelector('.scene-prompt');

    card.querySelector('.scene-preview').addEventListener('click', ev => {
      const playBtn = ev.target.closest('.scene-play-pill');
      if (playBtn) {
        ev.stopPropagation();
        const sc = p.scenes[idx];
        openLightbox({
          mode: 'video',
          sceneIdx: idx,
          title: `第 ${sc.sceneIndex} 幕 · 动态渲染预览`,
          videoUrl: playBtn.dataset.vid,
          caption: sc.text,
        });
        return;
      }
      if (p.scenes[idx]?.imageFile) openSceneLightbox(idx);
    });

    card.querySelector('.btn-save-prompt').addEventListener('click', async () => {
      try {
        await apiJson(`/api/projects/${p.projectId}/scene/${sid}/prompt`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ prompt_zh: promptEl.value }),
        });
        toast(`已保存第 ${idx + 1} 幕提示词`);
      } catch (e) { toast(e.message, true); }
    });

    card.querySelector('.btn-gen-one').addEventListener('click', () => {
      const prov = $('sbProviderOverride').value || null;
      runJob('images', { scene_ids: [sid], provider: prov, overwrite: true });
    });

    card.querySelector('.inp-upload-img').addEventListener('change', async ev => {
      const f = ev.target.files[0];
      if (!f) return;
      const fd = new FormData();
      fd.append('file', f);
      try {
        await apiJson(`/api/projects/${p.projectId}/scene/${sid}/image`, { method: 'POST', body: fd });
        toast(`已替换第 ${idx + 1} 幕图片`);
        await openProject(p.projectId, false);
      } catch (e) { toast(e.message, true); }
    });

    card.querySelector('.btn-edit-one').addEventListener('click', () => {
      state.ed.sceneIdx = idx;
      switchTab('editor');
    });
  });
}

$('btnGenAllImages').addEventListener('click', () => {
  const prov = $('sbProviderOverride').value || null;
  runJob('images', { provider: prov, overwrite: false });
});
$('btnAutoAnnotateAll').addEventListener('click', () => runJob('annotate', { overwrite: true }));
$('btnGoExport').addEventListener('click', () => switchTab('export'));

// ==================== 灯箱大图/视频预览 ====================
function openLightbox({ mode, title, imgUrl = '', videoUrl = '', caption = '', sceneIdx = -1 }) {
  state.lightbox = { mode, sceneIdx };
  $('lightboxTitle').textContent = title || '';
  $('lightboxCaption').textContent = caption || '';
  $('lightboxCaption').classList.toggle('hidden', !caption);

  const img = $('lightboxImg');
  const vid = $('lightboxVideo');
  if (mode === 'video') {
    img.classList.add('hidden');
    vid.classList.remove('hidden');
    vid.src = videoUrl;
    vid.play().catch(() => {});
  } else {
    vid.pause();
    vid.classList.add('hidden');
    img.classList.remove('hidden');
    img.src = imgUrl;
  }

  const showNav = mode === 'scene' && state.project?.scenes?.length > 1;
  $('lbPrevBtn').classList.toggle('hidden', !showNav);
  $('lbNextBtn').classList.toggle('hidden', !showNav);
  $('lightboxModal').classList.remove('hidden');
}

function openSceneLightbox(idx) {
  const p = state.project;
  if (!p) return;
  const sc = p.scenes[idx];
  if (!sc || !sc.imageFile) return;
  openLightbox({
    mode: 'scene',
    sceneIdx: idx,
    title: `第 ${sc.sceneIndex} / ${p.scenes.length} 幕 · ${sc.sceneId}`,
    imgUrl: `/projects-media/${p.projectId}/${sc.imageFile}?t=${Date.now()}`,
    caption: sc.text,
  });
}

function closeLightbox() {
  $('lightboxVideo').pause();
  $('lightboxModal').classList.add('hidden');
  state.lightbox = { mode: null, sceneIdx: -1 };
}

function stepLightbox(delta) {
  if (state.lightbox.mode !== 'scene' || !state.project) return;
  const scenes = state.project.scenes;
  let i = state.lightbox.sceneIdx;
  for (let k = 0; k < scenes.length; k++) {
    i = (i + delta + scenes.length) % scenes.length;
    if (scenes[i].imageFile) {
      openSceneLightbox(i);
      return;
    }
  }
}

$('lbCloseBtn').addEventListener('click', closeLightbox);
$('lbPrevBtn').addEventListener('click', () => stepLightbox(-1));
$('lbNextBtn').addEventListener('click', () => stepLightbox(1));
$('lightboxModal').addEventListener('click', e => {
  if (e.target === $('lightboxModal')) closeLightbox();
});

// ==================== 5. 交互式区域标注编辑器（光标反馈 + 画框 + 快捷键） ====================
const edEls = () => state.ed.cfg ? state.ed.cfg.elements : [];
const elEndMs = e => e.reveal.startMs + e.reveal.durationMs;
function edTotalMs() {
  const arr = edEls();
  const maxEnd = arr.length ? Math.max(...arr.map(elEndMs)) : 0;
  return Math.max(state.ed.cfg?.sceneDurationMs || 0, maxEnd + 200, 1000);
}

async function saveCurrentAnnotation(silent = false) {
  if (!state.project || !state.ed.cfg) return false;
  const sc = state.project.scenes[state.ed.sceneIdx];
  await apiJson(`/api/projects/${state.project.projectId}/scene/${sc.sceneId}/annotation`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(state.ed.cfg),
  });
  state.ed.dirty = false;
  $('edDirtyFlag').textContent = '';
  if (!silent) toast(`已保存第 ${sc.sceneIndex} 幕区域标注`);
  return true;
}

async function loadEditorScene(idx, force = false) {
  const p = state.project;
  if (!p || !p.scenes.length) return;
  if (!force && state.ed.dirty) {
    if (confirm('当前幕有未保存的区域修改，是否先自动保存再切换？')) {
      try { await saveCurrentAnnotation(true); } catch (e) { toast(e.message, true); return; }
    }
  }
  edPause();
  idx = clamp(idx, 0, p.scenes.length - 1);
  state.ed.sceneIdx = idx;
  state.ed.sel = 0;
  state.ed.time = 0;
  state.ed.dirty = false;
  $('edDirtyFlag').textContent = '';

  const sel = $('edSceneSel');
  sel.innerHTML = p.scenes.map((s, i) => `<option value="${i}">第 ${i + 1} 幕 · ${s.sceneId} (${(s.sceneDurationMs / 1000).toFixed(1)}s)</option>`).join('');
  sel.value = idx;

  const sc = p.scenes[idx];
  const videoBox = $('edSceneVideoBox');
  if (sc.videoFile) {
    videoBox.classList.remove('hidden');
    $('edSceneVideo').src = `/projects-media/${p.projectId}/${sc.videoFile}?t=${Date.now()}`;
  } else {
    videoBox.classList.add('hidden');
  }

  if (!sc.imageFile) {
    edCanvas.classList.add('hidden');
    $('edEmptyHint').classList.remove('hidden');
    state.ed.cfg = null;
    state.ed.img = null;
    renderElemList();
    syncPropInputs();
    return;
  }

  edCanvas.classList.remove('hidden');
  $('edEmptyHint').classList.add('hidden');

  const annResp = await apiJson(`/api/projects/${p.projectId}/scene/${sc.sceneId}/annotation`);
  const img = new Image();
  img.crossOrigin = 'anonymous';
  img.onload = () => {
    state.ed.img = img;
    state.ed.cfg = annResp.exists && annResp.annotation ? annResp.annotation : {
      sceneId: sc.sceneId,
      canvas: { width: img.naturalWidth, height: img.naturalHeight },
      storyBasis: sc.text,
      sceneDurationMs: sc.sceneDurationMs,
      elements: [],
    };
    samplePaperColor();
    renderElemList();
    syncPropInputs();
    edSetTime(0);
  };
  img.src = `/projects-media/${p.projectId}/${sc.imageFile}?t=${Date.now()}`;
}

function samplePaperColor() {
  try {
    const t = document.createElement('canvas');
    t.width = state.ed.img.naturalWidth;
    t.height = state.ed.img.naturalHeight;
    const tc = t.getContext('2d');
    tc.drawImage(state.ed.img, 0, 0);
    const pts = [[3, 3], [t.width - 4, 3], [3, t.height - 4], [t.width - 4, t.height - 4]];
    let r = 0, g = 0, b = 0;
    pts.forEach(([x, y]) => {
      const d = tc.getImageData(x, y, 1, 1).data;
      r += d[0]; g += d[1]; b += d[2];
    });
    state.ed.paper = `rgb(${Math.round(r / 4)},${Math.round(g / 4)},${Math.round(b / 4)})`;
  } catch {
    state.ed.paper = '#f6f1e3';
  }
}

function edRenderCanvas() {
  const cfg = state.ed.cfg, img = state.ed.img;
  if (!cfg || !img) return;
  const w = cfg.canvas.width, h = cfg.canvas.height;
  edCanvas.width = w;
  edCanvas.height = h;
  edCtx.fillStyle = state.ed.paper;
  edCtx.fillRect(0, 0, w, h);

  const arr = edEls();
  const done = arr.length ? Math.max(...arr.map(elEndMs)) : 0;
  const showFull = !arr.length || (!state.ed.playing && state.ed.time <= 0) || state.ed.time >= done + 250;

  if (showFull) {
    edCtx.drawImage(img, 0, 0, w, h);
  } else {
    let active = null;
    const ordered = arr.slice().sort((a, b) => a.reveal.startMs - b.reveal.startMs);
    maskCanvas.width = w;
    maskCanvas.height = h;
    maskCtx.clearRect(0, 0, w, h);

    ordered.forEach((e, index) => {
      const p = clamp((state.ed.time - e.reveal.startMs) / Math.max(1, e.reveal.durationMs), 0, 1);
      if (!p) return;
      const r = e.region;
      const dir = e.reveal.direction;
      let rx = r.x, ry = r.y, rw = r.width, rh = r.height;
      if (dir === 'left_to_right') rw = r.width * p;
      else if (dir === 'right_to_left') { rx = r.x + r.width * (1 - p); rw = r.width * p; }
      else if (dir === 'bottom_to_top') { ry = r.y + r.height * (1 - p); rh = r.height * p; }
      else rh = r.height * p;

      maskCtx.save();
      maskCtx.beginPath();
      maskCtx.rect(rx, ry, rw, rh);
      maskCtx.clip();
      maskCtx.drawImage(img, 0, 0, w, h);
      maskCtx.restore();

      maskCtx.save();
      maskCtx.globalCompositeOperation = 'destination-out';
      maskCtx.fillStyle = '#000';
      ordered.slice(index + 1).forEach(later => {
        const lr = later.region;
        maskCtx.fillRect(lr.x, lr.y, lr.width, lr.height);
      });
      maskCtx.restore();
      if (p > 0 && p < 1) active = [e, p];
    });
    edCtx.drawImage(maskCanvas, 0, 0);

    if (active && handImg.complete && handImg.naturalWidth) {
      const [e, p] = active;
      const r = e.region;
      const tx = e.reveal.direction === 'left_to_right' ? r.x + r.width * p : r.x + r.width / 2 + Math.sin(p * 18) * 18;
      const ty = e.reveal.direction === 'left_to_right' ? r.y + r.height / 2 + Math.sin(p * 18) * 18 : r.y + r.height * p;
      const scale = (w / 1672) * 0.36;
      edCtx.drawImage(handImg, tx, ty, handImg.width * scale, handImg.height * scale);
    }
  }

  if (state.ed.showOverlay && arr.length) {
    arr.forEach((e, i) => {
      const r = e.region, focus = i === state.ed.sel;
      edCtx.save();
      edCtx.strokeStyle = focus ? '#2563EB' : '#D96B27';
      edCtx.fillStyle = focus ? 'rgba(37, 99, 235, 0.13)' : 'rgba(217, 107, 39, 0.08)';
      edCtx.lineWidth = focus ? 4 : 2.5;
      edCtx.setLineDash(focus ? [] : [9, 6]);
      edCtx.fillRect(r.x, r.y, r.width, r.height);
      edCtx.strokeRect(r.x, r.y, r.width, r.height);
      edCtx.setLineDash([]);

      edCtx.fillStyle = focus ? '#2563EB' : '#D96B27';
      edCtx.beginPath();
      edCtx.arc(r.x + 18, r.y + 18, 15, 0, Math.PI * 2);
      edCtx.fill();
      edCtx.fillStyle = '#fff';
      edCtx.font = 'bold 16px sans-serif';
      edCtx.textAlign = 'center';
      edCtx.textBaseline = 'middle';
      edCtx.fillText(String(i + 1), r.x + 18, r.y + 18);

      if (focus) {
        edCtx.fillStyle = '#fff';
        edCtx.strokeStyle = '#2563EB';
        edCtx.lineWidth = 3;
        Object.values(edHandles(r)).forEach(([hx, hy]) => {
          edCtx.fillRect(hx - 9, hy - 9, 18, 18);
          edCtx.strokeRect(hx - 9, hy - 9, 18, 18);
        });
      }
      edCtx.restore();
    });
  }

  // 正在画新框的虚线预览
  if (state.ed.drawNew) {
    const d = state.ed.drawNew;
    const x = Math.min(d.start.x, d.cur.x);
    const y = Math.min(d.start.y, d.cur.y);
    const rw = Math.abs(d.cur.x - d.start.x);
    const rh = Math.abs(d.cur.y - d.start.y);
    edCtx.save();
    edCtx.strokeStyle = '#2563EB';
    edCtx.fillStyle = 'rgba(37, 99, 235, 0.14)';
    edCtx.lineWidth = 3;
    edCtx.setLineDash([8, 6]);
    edCtx.fillRect(x, y, rw, rh);
    edCtx.strokeRect(x, y, rw, rh);
    edCtx.restore();
  }
}

function edHandles(r) {
  return {
    tl: [r.x, r.y], t: [r.x + r.width / 2, r.y], tr: [r.x + r.width, r.y],
    r: [r.x + r.width, r.y + r.height / 2], br: [r.x + r.width, r.y + r.height],
    b: [r.x + r.width / 2, r.y + r.height], bl: [r.x, r.y + r.height], l: [r.x, r.y + r.height / 2],
  };
}

const HANDLE_CURSORS = {
  tl: 'nwse-resize', br: 'nwse-resize',
  tr: 'nesw-resize', bl: 'nesw-resize',
  t: 'ns-resize', b: 'ns-resize',
  l: 'ew-resize', r: 'ew-resize',
  move: 'move',
};

function edHitTest(pt) {
  const arr = edEls();
  for (let i = arr.length - 1; i >= 0; i--) {
    const r = arr[i].region;
    if (pt.x >= r.x - 16 && pt.x <= r.x + r.width + 16 && pt.y >= r.y - 16 && pt.y <= r.y + r.height + 16) {
      for (const [name, [hx, hy]] of Object.entries(edHandles(r))) {
        if (Math.abs(pt.x - hx) <= 16 && Math.abs(pt.y - hy) <= 16) return { index: i, handle: name };
      }
      return { index: i, handle: 'move' };
    }
  }
  return null;
}

function edMarkDirty() {
  state.ed.dirty = true;
  $('edDirtyFlag').textContent = '● 未保存';
}

function renderElemList() {
  const arr = edEls();
  $('edElemCount').textContent = `(${arr.length})`;
  const ul = $('edElemList');
  ul.innerHTML = arr.map((e, i) => `
    <li draggable="true" data-i="${i}" class="${i === state.ed.sel ? 'sel' : ''}">
      <span class="o">#${i + 1}</span>
      <span class="t">${(e.reveal.startMs / 1000).toFixed(1)}s</span>
      <span class="nm">${escapeHtml(e.label || e.id)}</span>
    </li>
  `).join('');
  ul.querySelectorAll('li').forEach(li => {
    const i = +li.dataset.i;
    li.addEventListener('click', () => { state.ed.sel = i; renderElemList(); syncPropInputs(); edRenderCanvas(); });
    li.addEventListener('dragstart', () => { state.ed.dragRow = i; });
    li.addEventListener('dragover', ev => { ev.preventDefault(); li.classList.add('over'); });
    li.addEventListener('dragleave', () => li.classList.remove('over'));
    li.addEventListener('drop', ev => {
      ev.preventDefault();
      li.classList.remove('over');
      const from = state.ed.dragRow;
      if (from < 0 || from === i) return;
      const [moved] = arr.splice(from, 1);
      arr.splice(i, 0, moved);
      arr.forEach((x, idx) => { x.sequence = idx + 1; });
      state.ed.sel = i;
      edMarkDirty();
      renderElemList();
      syncPropInputs();
      edRenderCanvas();
    });
  });
}

const PROP_IDS = ['f_label', 'f_x', 'f_y', 'f_w', 'f_h', 'f_dir', 'f_start', 'f_end', 'f_dur'];
function syncPropInputs() {
  const e = edEls()[state.ed.sel];
  const on = !!e;
  PROP_IDS.forEach(id => { $(id).disabled = !on; });
  $('f_dur').disabled = true;
  $('f_sub').disabled = !on;
  $('edDelBtn').disabled = !on;
  if (!on) {
    PROP_IDS.forEach(id => { $(id).value = ''; });
    $('f_sub').value = '';
    return;
  }
  $('f_label').value = e.label || '';
  $('f_x').value = Math.round(e.region.x);
  $('f_y').value = Math.round(e.region.y);
  $('f_w').value = Math.round(e.region.width);
  $('f_h').value = Math.round(e.region.height);
  $('f_dir').value = e.reveal.direction || 'top_to_bottom';
  $('f_start').value = e.reveal.startMs;
  $('f_end').value = elEndMs(e);
  $('f_dur').value = e.reveal.durationMs;
  $('f_sub').value = e.subtitle || '';
}

function applyPropInputs() {
  const e = edEls()[state.ed.sel];
  if (!e) return;
  e.label = $('f_label').value;
  e.region.x = Math.max(0, Math.round(+$('f_x').value || 0));
  e.region.y = Math.max(0, Math.round(+$('f_y').value || 0));
  e.region.width = Math.max(20, Math.round(+$('f_w').value || 20));
  e.region.height = Math.max(20, Math.round(+$('f_h').value || 20));
  e.reveal.direction = $('f_dir').value;
  const st = Math.max(0, Math.round(+$('f_start').value || 0));
  const en = Math.max(st + 100, Math.round(+$('f_end').value || st + 100));
  e.reveal.startMs = st;
  e.reveal.durationMs = en - st;
  $('f_dur').value = e.reveal.durationMs;
  edMarkDirty();
  renderElemList();
  edRenderCanvas();
}

PROP_IDS.forEach(id => { if (id !== 'f_dur') $(id).addEventListener('input', applyPropInputs); });
$('f_sub').addEventListener('input', () => {
  const e = edEls()[state.ed.sel];
  if (!e) return;
  e.subtitle = $('f_sub').value;
  edMarkDirty();
});

function edPoint(evt) {
  const b = edCanvas.getBoundingClientRect();
  return {
    x: clamp((evt.clientX - b.left) * edCanvas.width / b.width, 0, edCanvas.width),
    y: clamp((evt.clientY - b.top) * edCanvas.height / b.height, 0, edCanvas.height),
  };
}

edCanvas.addEventListener('pointerdown', evt => {
  if (!state.ed.cfg) return;
  const pt = edPoint(evt);
  const hit = edHitTest(pt);
  if (hit) {
    state.ed.sel = hit.index;
    const r = edEls()[hit.index].region;
    state.ed.drag = { handle: hit.handle, pt, rect: { ...r } };
    edCanvas.setPointerCapture(evt.pointerId);
    renderElemList();
    syncPropInputs();
    edRenderCanvas();
    return;
  }
  // 空白处直接拖拽画新框
  state.ed.drawNew = { start: pt, cur: pt };
  edCanvas.setPointerCapture(evt.pointerId);
});

edCanvas.addEventListener('pointermove', evt => {
  if (!state.ed.cfg) return;
  const pt = edPoint(evt);
  if (state.ed.drawNew) {
    state.ed.drawNew.cur = pt;
    edRenderCanvas();
    return;
  }
  if (!state.ed.drag) {
    const hit = edHitTest(pt);
    edCanvas.style.cursor = hit ? (HANDLE_CURSORS[hit.handle] || 'move') : 'crosshair';
    return;
  }
  const r = edEls()[state.ed.sel].region;
  const base = state.ed.drag.rect;
  const dx = pt.x - state.ed.drag.pt.x, dy = pt.y - state.ed.drag.pt.y;
  const W = state.ed.cfg.canvas.width, H = state.ed.cfg.canvas.height;
  const h = state.ed.drag.handle;
  if (h === 'move') {
    r.x = Math.round(clamp(base.x + dx, 0, W - base.width));
    r.y = Math.round(clamp(base.y + dy, 0, H - base.height));
  } else {
    let left = base.x, right = base.x + base.width, top = base.y, bottom = base.y + base.height;
    if (h.includes('l')) left = clamp(base.x + dx, 0, right - 24);
    if (h.includes('r')) right = clamp(base.x + base.width + dx, left + 24, W);
    if (h.includes('t')) top = clamp(base.y + dy, 0, bottom - 24);
    if (h.includes('b')) bottom = clamp(base.y + base.height + dy, top + 24, H);
    r.x = Math.round(left); r.y = Math.round(top);
    r.width = Math.round(right - left); r.height = Math.round(bottom - top);
  }
  edMarkDirty();
  syncPropInputs();
  edRenderCanvas();
});

edCanvas.addEventListener('pointerup', () => {
  if (state.ed.drawNew && state.ed.cfg) {
    const d = state.ed.drawNew;
    const x = Math.round(Math.min(d.start.x, d.cur.x));
    const y = Math.round(Math.min(d.start.y, d.cur.y));
    const rw = Math.round(Math.abs(d.cur.x - d.start.x));
    const rh = Math.round(Math.abs(d.cur.y - d.start.y));
    state.ed.drawNew = null;
    if (rw >= 28 && rh >= 28) {
      const arr = edEls();
      const lastEnd = arr.length ? Math.max(...arr.map(elEndMs)) : 120;
      arr.push({
        id: `region_${arr.length + 1}`,
        label: `区域 ${arr.length + 1}`,
        sequence: arr.length + 1,
        subtitle: '',
        type: 'structure',
        region: { x, y, width: rw, height: rh },
        reveal: { direction: rw > rh * 1.25 ? 'left_to_right' : 'top_to_bottom', startMs: lastEnd, durationMs: 2000, maskPaddingPx: 20, protectedRegions: [] },
      });
      state.ed.sel = arr.length - 1;
      edMarkDirty();
      renderElemList();
      syncPropInputs();
    }
    edRenderCanvas();
  }
  state.ed.drag = null;
});

function edSetTime(ms) {
  const dur = edTotalMs();
  state.ed.time = clamp(ms, 0, dur);
  $('edTimeline').value = dur ? Math.round((state.ed.time / dur) * 1000) : 0;
  $('edTimeLabel').textContent = `${(state.ed.time / 1000).toFixed(2)}s / ${(dur / 1000).toFixed(2)}s`;
  edRenderCanvas();
}
function edPause() { state.ed.playing = false; $('edPlayBtn').textContent = '▶ 预览'; }
function edPlay() {
  if (!state.ed.cfg) return;
  if (state.ed.time >= edTotalMs()) state.ed.time = 0;
  state.ed.playing = true;
  $('edPlayBtn').textContent = '⏸ 暂停';
  state.ed.lastTs = performance.now();
  requestAnimationFrame(function tick(ts) {
    if (!state.ed.playing) return;
    edSetTime(state.ed.time + (ts - state.ed.lastTs));
    state.ed.lastTs = ts;
    if (state.ed.time >= edTotalMs()) { edPause(); return; }
    requestAnimationFrame(tick);
  });
}

$('edPlayBtn').addEventListener('click', () => (state.ed.playing ? edPause() : edPlay()));
$('edTimeline').addEventListener('input', e => { edPause(); edSetTime((+e.target.value / 1000) * edTotalMs()); });
$('edOverlayToggle').addEventListener('change', e => { state.ed.showOverlay = e.target.checked; edRenderCanvas(); });
$('edSceneSel').addEventListener('change', e => loadEditorScene(+e.target.value));
$('edPrevBtn').addEventListener('click', () => loadEditorScene(state.ed.sceneIdx - 1));
$('edNextBtn').addEventListener('click', () => loadEditorScene(state.ed.sceneIdx + 1));

$('edEvenTimeBtn').addEventListener('click', () => {
  const arr = edEls();
  if (!arr.length || !state.ed.cfg) return;
  const total = Math.max(1200, (state.ed.cfg.sceneDurationMs || 10000) - 300);
  const per = Math.max(400, Math.floor(total / arr.length));
  let cursor = 120;
  arr.forEach((e, idx) => {
    e.sequence = idx + 1;
    e.reveal.startMs = cursor;
    e.reveal.durationMs = per;
    cursor += per;
  });
  edMarkDirty();
  renderElemList();
  syncPropInputs();
  edRenderCanvas();
  toast('已按当前顺序均匀分配本幕绘制时间');
});

$('edAddBtn').addEventListener('click', () => {
  if (!state.ed.cfg) return;
  const arr = edEls(), W = state.ed.cfg.canvas.width, H = state.ed.cfg.canvas.height;
  const lastEnd = arr.length ? Math.max(...arr.map(elEndMs)) : 200;
  arr.push({
    id: `region_${arr.length + 1}`,
    label: `新区域 ${arr.length + 1}`,
    sequence: arr.length + 1,
    subtitle: '',
    type: 'structure',
    region: { x: Math.round(W * 0.12), y: Math.round(H * 0.12), width: Math.round(W * 0.28), height: Math.round(H * 0.36) },
    reveal: { direction: 'top_to_bottom', startMs: lastEnd, durationMs: 2000, maskPaddingPx: 20, protectedRegions: [] },
  });
  state.ed.sel = arr.length - 1;
  edMarkDirty();
  renderElemList();
  syncPropInputs();
  edRenderCanvas();
});

function deleteSelectedBox() {
  const arr = edEls();
  if (!arr.length) return;
  arr.splice(state.ed.sel, 1);
  arr.forEach((x, idx) => { x.sequence = idx + 1; });
  state.ed.sel = Math.max(0, state.ed.sel - 1);
  edMarkDirty();
  renderElemList();
  syncPropInputs();
  edRenderCanvas();
}
$('edDelBtn').addEventListener('click', deleteSelectedBox);

$('edAutoBtn').addEventListener('click', () => {
  if (!state.project) return;
  const sc = state.project.scenes[state.ed.sceneIdx];
  runJob('annotate', { scene_ids: [sc.sceneId], overwrite: true });
});

$('edSaveBtn').addEventListener('click', async () => {
  try { await saveCurrentAnnotation(false); } catch (e) { toast(e.message, true); }
});

$('edRenderOneBtn').addEventListener('click', async () => {
  if (!state.project) return;
  const sc = state.project.scenes[state.ed.sceneIdx];
  if (state.ed.dirty && state.ed.cfg) {
    try { await saveCurrentAnnotation(true); } catch (e) { toast(e.message, true); return; }
  }
  runJob('render', { scene_ids: [sc.sceneId], render_options: collectRenderOptions(), overwrite: true });
});

// ==================== 6. 渲染与导出（场景预设 + 一键出片） ====================
function applyRenderPreset(key) {
  const p = RENDER_PRESETS[key];
  if (!p) return;
  document.querySelectorAll('#renderPresetGrid .preset-card').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.preset === key);
  });
  $('exDrawStyle').value = p.draw_style;
  $('exHandPreset').value = p.hand_preset;
  $('exWipeAngle').value = String(p.wipe_angle_deg);
  $('exHandAngle').value = String(p.hand_angle_deg);
  $('exHandScale').value = String(p.hand_scale);
  $('exHandSway').value = String(p.hand_sway_deg);
  $('exInkPath').value = p.ink_path_mode;
  $('exColorFill').value = p.color_fill;
  $('exBurnSub').checked = p.burn_subtitles;
  $('exPenSfx').checked = p.enable_pen_sfx;
}

document.querySelectorAll('#renderPresetGrid .preset-card').forEach(btn => {
  btn.addEventListener('click', () => {
    applyRenderPreset(btn.dataset.preset);
    toast(`已应用「${btn.querySelector('.preset-name').textContent}」预设`);
  });
});

function collectRenderOptions() {
  const hand = $('exHandPreset').value;
  return {
    fps: +$('exFps').value,
    cap_long_edge: +$('exCapEdge').value,
    draw_style: $('exDrawStyle').value,
    ink_path_mode: $('exInkPath').value,
    color_fill: $('exColorFill').value,
    canvas_hex: $('exCanvasHex').value,
    hand_preset: hand,
    hand_angle_deg: +$('exHandAngle').value || 0,
    hand_scale: +$('exHandScale').value || 0.62,
    hand_flip: $('exHandFlip').checked,
    hand_sway_deg: +$('exHandSway').value || 0,
    wipe_angle_deg: +$('exWipeAngle').value,
    bare_tip: hand === 'none',
  };
}

function collectComposeOptions() {
  return {
    burn_subtitles: $('exBurnSub').checked,
    enable_pen_sfx: $('exPenSfx').checked,
    transition: $('exTransition').value,
    bgm_path: $('exBgmPath').value.trim(),
  };
}

function syncExportTab() {
  const p = state.project;
  const player = $('finalVideoPlayer');
  const empty = $('finalVideoEmpty');
  const dl = $('downloadFinalBtn');
  if (!p) {
    $('exportProjectInfo').textContent = '选择或创建项目后即可在此观看最终成片';
    player.classList.add('hidden');
    empty.classList.remove('hidden');
    dl.classList.add('hidden');
    return;
  }
  $('exportProjectInfo').textContent = `${p.title} · 共 ${p.scenes.length} 幕 · 总时长 ${(p.totalDurationMs / 1000).toFixed(1)} 秒`;
  if (p.finalVideoFile) {
    const url = `/projects-media/${p.projectId}/${p.finalVideoFile}?t=${Date.now()}`;
    player.src = url;
    player.classList.remove('hidden');
    empty.classList.add('hidden');
    dl.href = url;
    dl.classList.remove('hidden');
  } else {
    player.classList.add('hidden');
    empty.classList.remove('hidden');
    dl.classList.add('hidden');
  }
}

$('btnRenderAndCompose').addEventListener('click', () => runJob('render-compose', {
  render_options: collectRenderOptions(),
  compose_options: collectComposeOptions(),
}, 'export'));
$('btnRenderAll').addEventListener('click', () => runJob('render', { render_options: collectRenderOptions(), overwrite: true }));
$('btnComposeFinal').addEventListener('click', () => runJob('compose', { compose_options: collectComposeOptions() }, 'export'));
$('btnRunRemaining').addEventListener('click', () => runJob('run-all', {
  render_options: collectRenderOptions(),
  compose_options: collectComposeOptions(),
}, 'export'));

// ==================== 7. 全局模型 / CLI / API Key 设置弹窗 ====================
function renderStatusPills(status) {
  const bar = $('providerStatusBar');
  if (!bar || !status) return;
  const pills = [
    { label: 'Antigravity CLI (agy)', ok: status.agy?.available, hint: status.agy?.available ? '已就绪' : '未安装' },
    { label: 'Claude CLI', ok: status.claude?.available, hint: status.claude?.available ? '已就绪' : '未安装' },
    { label: 'Gemini API', ok: status.gemini?.configured, hint: status.gemini?.configured ? '已填 Key' : '未填 Key' },
    { label: 'OpenAI 兼容', ok: status.openai?.configured, hint: status.openai?.configured ? '已填 Key' : '未填 Key' },
    { label: 'ComfyUI', ok: false, hint: status.comfyui?.url || '127.0.0.1:8188' },
  ];
  bar.innerHTML = pills.map(p =>
    `<span class="stat-pill ${p.ok ? 'ok' : 'warn'}">${p.ok ? '●' : '○'} ${escapeHtml(p.label)}：${escapeHtml(p.hint)}</span>`
  ).join('');

  const anyReady = pills.some(p => p.ok);
  $('settingsReadyDot')?.classList.toggle('ready', anyReady);
}

async function loadSettings(openModal = false) {
  const data = await apiJson('/api/settings');
  const s = data.settings || {};
  renderStatusPills(data.status);

  let effProvider = s.image_provider;
  if (!effProvider || effProvider === 'mock') {
    effProvider = data.status?.agy?.available ? 'agy'
      : data.status?.gemini?.configured ? 'gemini'
      : data.status?.openai?.configured ? 'openai'
      : data.status?.claude?.available ? 'claude-svg'
      : 'gemini';
  }
  if ($('inProvider')) $('inProvider').value = effProvider;
  if ($('cfgImageProvider')) $('cfgImageProvider').value = effProvider;
  if ($('cfgVlmProvider')) $('cfgVlmProvider').value = s.vlm_provider || 'auto';
  if ($('cfgAgyPath')) $('cfgAgyPath').value = s.agy_cli_path || '';
  if ($('cfgClaudePath')) $('cfgClaudePath').value = s.claude_cli_path || '';
  if ($('cfgGeminiKey')) $('cfgGeminiKey').value = s.gemini_api_key || '';
  if ($('cfgGeminiModel')) $('cfgGeminiModel').value = s.gemini_image_model || 'gemini-2.0-flash-exp-image-generation';
  if ($('cfgGeminiBase')) $('cfgGeminiBase').value = s.gemini_base_url || 'https://generativelanguage.googleapis.com';
  if ($('cfgOpenaiKey')) $('cfgOpenaiKey').value = s.openai_api_key || '';
  if ($('cfgOpenaiModel')) $('cfgOpenaiModel').value = s.openai_image_model || 'gpt-image-1';
  if ($('cfgOpenaiBase')) $('cfgOpenaiBase').value = s.openai_base_url || 'https://api.openai.com/v1';
  if ($('cfgComfyUrl')) $('cfgComfyUrl').value = s.comfyui_base_url || 'http://127.0.0.1:8188';
  if ($('cfgComfyWf')) $('cfgComfyWf').value = s.comfyui_workflow_path || '';
  if ($('cfgLlmKey')) $('cfgLlmKey').value = s.llm_api_key || '';
  if ($('cfgLlmBase')) $('cfgLlmBase').value = s.llm_base_url || 'https://api.openai.com/v1';
  if ($('cfgLlmModel')) $('cfgLlmModel').value = s.llm_model || 'gpt-4o-mini';
  if ($('cfgTtsProvider')) $('cfgTtsProvider').value = s.tts_provider || 'edge';
  if ($('cfgElevenKey')) $('cfgElevenKey').value = s.elevenlabs_api_key || '';
  if ($('cfgMinimaxKey')) $('cfgMinimaxKey').value = s.minimax_api_key || '';
  if ($('cfgMinimaxGroup')) $('cfgMinimaxGroup').value = s.minimax_group_id || '';
  if ($('cfgTtsHttpUrl')) $('cfgTtsHttpUrl').value = s.tts_http_url || '';
  if ($('cfgTtsVoiceMap')) $('cfgTtsVoiceMap').value = s.tts_voice_map || '';

  if (openModal) {
    $('settingsTestMsg').textContent = '';
    $('settingsModal').classList.remove('hidden');
  }
}

$('openSettingsBtn').addEventListener('click', () => loadSettings(true));
$('closeSettingsBtn').addEventListener('click', () => $('settingsModal').classList.add('hidden'));
$('cancelSettingsBtn').addEventListener('click', () => $('settingsModal').classList.add('hidden'));
$('settingsModal').addEventListener('click', e => {
  if (e.target === $('settingsModal')) $('settingsModal').classList.add('hidden');
});

async function saveSettingsFromModal() {
  const payload = {
    image_provider: $('cfgImageProvider').value,
    vlm_provider: $('cfgVlmProvider').value,
    agy_cli_path: $('cfgAgyPath').value.trim(),
    claude_cli_path: $('cfgClaudePath').value.trim(),
    gemini_api_key: $('cfgGeminiKey').value.trim(),
    gemini_image_model: $('cfgGeminiModel').value.trim(),
    gemini_base_url: $('cfgGeminiBase').value.trim(),
    openai_api_key: $('cfgOpenaiKey').value.trim(),
    openai_image_model: $('cfgOpenaiModel').value.trim(),
    openai_base_url: $('cfgOpenaiBase').value.trim(),
    comfyui_base_url: $('cfgComfyUrl').value.trim(),
    comfyui_workflow_path: $('cfgComfyWf').value.trim(),
    llm_api_key: $('cfgLlmKey').value.trim(),
    llm_base_url: $('cfgLlmBase').value.trim(),
    llm_model: $('cfgLlmModel').value.trim(),
    tts_provider: $('cfgTtsProvider').value,
    elevenlabs_api_key: $('cfgElevenKey').value.trim(),
    minimax_api_key: $('cfgMinimaxKey').value.trim(),
    minimax_group_id: $('cfgMinimaxGroup').value.trim(),
    tts_http_url: $('cfgTtsHttpUrl').value.trim(),
    tts_voice_map: $('cfgTtsVoiceMap').value.trim(),
  };
  const data = await apiJson('/api/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  renderStatusPills(data.status);
  $('inProvider').value = payload.image_provider;
  return data;
}

$('saveSettingsBtn').addEventListener('click', async () => {
  try {
    await saveSettingsFromModal();
    $('settingsModal').classList.add('hidden');
    toast('配置已写入 .env 并立即生效！');
  } catch (e) { toast(e.message, true); }
});

document.querySelectorAll('.btn-test-prov').forEach(btn => {
  btn.addEventListener('click', async () => {
    const prov = btn.dataset.prov;
    $('settingsTestMsg').textContent = `正在检测 ${prov}…`;
    try {
      await saveSettingsFromModal();
      const res = await apiJson('/api/settings/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ provider: prov }),
      });
      $('settingsTestMsg').textContent = (res.ok ? '✅ ' : '❌ ') + res.detail;
      toast(res.detail, !res.ok);
    } catch (e) {
      $('settingsTestMsg').textContent = '❌ ' + e.message;
      toast(e.message, true);
    }
  });
});

// ==================== 8. 全局键盘快捷键 ====================
document.addEventListener('keydown', e => {
  // 弹窗 Esc 关闭 & 灯箱切图
  if (!$('lightboxModal').classList.contains('hidden')) {
    if (e.key === 'Escape') { closeLightbox(); return; }
    if (e.key === 'ArrowLeft') { stepLightbox(-1); return; }
    if (e.key === 'ArrowRight') { stepLightbox(1); return; }
  }
  if (!$('settingsModal').classList.contains('hidden')) {
    if (e.key === 'Escape') { $('settingsModal').classList.add('hidden'); return; }
  }

  // 编辑器快捷键（避免在输入框内误触发）
  if (activeTabName() !== 'editor' || !state.ed.cfg) return;
  const tag = (e.target?.tagName || '').toLowerCase();
  const inInput = tag === 'input' || tag === 'textarea' || tag === 'select';

  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
    e.preventDefault();
    saveCurrentAnnotation(false).catch(err => toast(err.message, true));
    return;
  }
  if (inInput) return;

  if (e.code === 'Space') {
    e.preventDefault();
    state.ed.playing ? edPause() : edPlay();
  } else if (e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault();
    deleteSelectedBox();
  } else if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(e.key)) {
    const cur = edEls()[state.ed.sel];
    if (!cur) return;
    e.preventDefault();
    const step = e.shiftKey ? 10 : 2;
    const W = state.ed.cfg.canvas.width, H = state.ed.cfg.canvas.height;
    if (e.key === 'ArrowLeft') cur.region.x = clamp(cur.region.x - step, 0, W - cur.region.width);
    if (e.key === 'ArrowRight') cur.region.x = clamp(cur.region.x + step, 0, W - cur.region.width);
    if (e.key === 'ArrowUp') cur.region.y = clamp(cur.region.y - step, 0, H - cur.region.height);
    if (e.key === 'ArrowDown') cur.region.y = clamp(cur.region.y + step, 0, H - cur.region.height);
    edMarkDirty();
    syncPropInputs();
    edRenderCanvas();
  }
});

// ==================== 启动初始化 ====================
(async function init() {
  updateOriginalBookHint();
  try {
    await Promise.all([loadCatalog(), refreshProjectList(), loadSettings(false)]);
  } catch (e) {
    toast('初始化加载失败：' + e.message, true);
  }
})();
