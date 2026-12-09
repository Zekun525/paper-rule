'use strict';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]));

const NAMES = {
  editor: '主编',
  reviewer: '审稿专家',
  evidence: '文献专家',
  writer: '写作专家',
  verifier: '复核专家',
};
const STATUSES = {
  ready: '待开始',
  running: '正在协作',
  awaiting_author: '待作者采用',
  accepted: '已采用',
  discarded: '未采用',
  undone: '已撤销',
  review_complete: '意见已整理',
  needs_author: '需要作者补充',
  failed: '本次未完成',
  interrupted: '可继续执行',
  superseded: '已按新要求重开',
};
const CHOICES = { address: '保留', defer: '暂缓', dismiss: '合并 / 不采纳' };
const CLASSIFICATIONS = {
  one_off_edit: '一次性修改',
  reusable_rule: '长期可复用规则',
  paper_specific_rule: '当前论文专用规则',
  exemplar: '范文示例',
  negative_example: '反例',
  research_fact: '研究事实',
  clarification_needed: '待澄清',
};

const ERROR_MESSAGES = {
  provider_not_configured: '尚未配置模型。请在本机设置 PAPERRULE_API_KEY 与 PAPERRULE_MODEL，或使用离线示例。',
  remote_consent_required: '请先勾选同意向远程模型发送本次材料。',
  document_has_newer_edits: '文稿已有后续版本，本次操作未覆盖，请基于最新文稿重新开始。',
  expert_context_too_large: '本次材料过长，请缩小到单个章节正文后再提交。',
  team_is_running: '该协作任务正在运行中。',
  expert_quote_not_found: '专家引用的原句无法对应原稿行号，已终止当前轮次。',
  rule_context_incomplete_or_conflicting: '当前规则上下文存在冲突、关系未绑定或范围歧义，请在「规则记忆」页处理后重试。',
};

const S = {
  csrf: '',
  run: null,
  seed: null,
  selectedRound: null,
  rules: [],
  feedback: [],
  papers: [],
  proposals: [],
  attachedFeedbackIds: new Set(),
  busy: false,
  poll: null,
  pendingProposal: null,
};

function message(text) {
  $('notice').textContent = text || '';
  $('notice').classList.toggle('hidden', !text);
}

async function api(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && S.csrf) {
    headers['X-CSRF-Token'] = S.csrf;
  }
  const response = await fetch('/api/' + path, {
    ...options,
    method,
    credentials: 'same-origin',
    headers,
  });
  if (!response.ok) {
    if (response.status === 401) {
      $('connect').classList.remove('hidden');
      throw new Error('需要通过终端打印的完整本地链接打开，或粘贴 owner_token 连接。');
    }
    let detail = {};
    try { detail = await response.json(); } catch {}
    const code = detail.error || '';
    const text = ERROR_MESSAGES[code] || (typeof detail.detail === 'string' ? detail.detail : '') || `请求失败（${response.status}）`;
    throw new Error(text);
  }
  return response.json();
}

const post = (path, body = {}) => api(path, { method: 'POST', body: JSON.stringify(body) });

async function safely(fn) {
  try {
    await fn();
  } catch (err) {
    message(ERROR_MESSAGES[err.message] || err.message);
  }
}

function switchTab(tab) {
  document.querySelectorAll('.page').forEach(el => el.classList.toggle('hidden', el.id !== tab));
  document.querySelectorAll('.nav').forEach(btn => btn.classList.toggle('active', btn.dataset.tab === tab));
  if (tab === 'feedback-page') safely(loadFeedbackTab);
  if (tab === 'memory') safely(loadMemoryTab);
  if (tab === 'evaluation') safely(loadEvaluationTab);
}

function editorView(view) {
  document.querySelectorAll('.editor-view').forEach(el => el.classList.toggle('hidden', el.id !== view + '-view'));
  document.querySelectorAll('.editor-tab').forEach(btn => btn.classList.toggle('selected', btn.dataset.view === view));
  if (view === 'versions') safely(loadVersions);
}

function setBusy(value) {
  S.busy = value;
  $('start').disabled = value;
  $('demo').disabled = value;
  ['goal', 'task', 'provider', 'rounds', 'paper-id', 'section', 'manuscript', 'reference', 'title'].forEach(id => {
    $(id).disabled = value;
  });
  $('start').innerHTML = value ? '专家协作中…' : '开始协作 <span>→</span>';
}

function readHashToken() {
  const params = new URLSearchParams(location.hash.slice(1));
  const token = params.get('owner_token') || params.get('token');
  if (token) {
    history.replaceState(null, '', location.pathname + location.search);
  }
  return token;
}

async function initialize(explicitToken = '') {
  const token = explicitToken || readHashToken();
  const res = await fetch('/api/session', token ? {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  } : { credentials: 'same-origin' });
  if (!res.ok) {
    $('connect').classList.remove('hidden');
    return;
  }
  const session = await res.json();
  S.csrf = session.csrf_token || '';
  $('connect').classList.add('hidden');
  const cfg = await api('studio/config');
  $('provider-pill').textContent = cfg.real_provider_configured
    ? `本机工作区 · 模型 ${cfg.default_model || '已分角色配置'}`
    : '本机工作区 · 离线示例模式';
  $('legacy-link').classList.toggle('hidden', !cfg.legacy_workbench_available);
  await Promise.all([refreshWorkbench(), loadEvaluationTab()]);
}

async function refreshWorkbench() {
  const [runs, papers, feedback] = await Promise.all([
    api('team/runs'),
    api('papers'),
    api('feedback'),
  ]);
  S.papers = papers;
  S.feedback = feedback;
  $('paper-options').innerHTML = papers.map(p => `<option value="${esc(p.paper_id)}">${esc(p.title || p.paper_id)}</option>`).join('');
  renderAttachedFeedback();
  await refreshContextPreview();
  $('history').innerHTML = runs.slice(0, 6).map(r => (
    `<button class="history-item" data-run="${esc(r.id)}">`
    + `${esc(r.goal.slice(0, 38))}${r.goal.length > 38 ? '…' : ''}`
    + `<small>${esc(STATUSES[r.status] || r.status)} · ${esc(r.paper_id || '')} · ${r.provider === 'demo' ? '示例' : '模型'}</small>`
    + `</button>`
  )).join('') || '<p class="micro">完成任务后，可以在这里回看。</p>';
}

async function refreshContextPreview() {
  const bundle = await post('studio/context-preview', {
    paper_id: $('paper-id').value.trim() || 'demo-paper',
    section: $('section').value.trim(),
    task: $('task').value,
  });
  const rules = bundle.rules || [];
  $('rule-count').textContent = rules.length;
  $('rules').innerHTML = rules.map(r => (
    `<div class="rule-item">`
    + `<button type="button" class="edit-memory" data-rule="${esc(r.id)}">${esc(r.title)} <small>v${r.version}</small></button>`
    + `<small>${esc(r.statement)}</small>`
    + `<small>${esc(r.why_loaded || '')}${r.pattern ? ' · ' + esc(r.pattern) : ''}</small>`
    + `</div>`
  )).join('') || '<p class="micro">当前作用域暂无已批准规则。可点击下方发起提案。</p>';
  const excluded = bundle.excluded_rules || [];
  $('excluded-count').textContent = excluded.length;
  $('excluded-rules-box').classList.toggle('hidden', !excluded.length);
  $('excluded-rules').innerHTML = excluded.map(ex => (
    `<div class="excluded-row"><code>${esc(ex.rule_id)}</code> · ${esc(ex.reason)}</div>`
  )).join('');
}

function renderAttachedFeedback() {
  if (!S.feedback.length) {
    $('attached-feedback-list').innerHTML = '<p class="micro">在「反馈与导入」归档意见后，可勾选带入本次任务。</p>';
    return;
  }
  $('attached-feedback-list').innerHTML = S.feedback.map(item => {
    const checked = S.attachedFeedbackIds.has(item.id) ? 'checked' : '';
    const latest = item.corrections?.length ? item.corrections.at(-1).classification : item.classification;
    return (
      `<label>`
      + `<input type="checkbox" class="attach-fb-box" data-fb-id="${esc(item.id)}" ${checked}>`
      + `<span><b>${esc(item.reviewer_id)}</b> [${esc(CLASSIFICATIONS[latest] || latest)}]：${esc(item.quote.slice(0, 60))}${item.quote.length > 60 ? '…' : ''}</span>`
      + `</label>`
    );
  }).join('');
}

function resetOutput() {
  S.selectedRound = null;
  $('round-tabs').classList.add('hidden');
  $('round-tabs').innerHTML = '';
  $('changes').innerHTML = '<p class="empty">写作专家完成后，在这里查看逐行补丁对照。</p>';
  $('issues').innerHTML = '<div class="empty review-empty">下一条任务的专家意见将显示在这里。</div>';
  $('trace').innerHTML = '';
  $('focus-chips').innerHTML = '';
  $('call-details').innerHTML = '';
  $('evidence-list').innerHTML = '<p class="empty">本地 BM25 检索命中的参考片段与附带意见显示在这里。</p>';
  $('version-list').innerHTML = '<p class="empty">当前文稿的版本快照与作者采用/撤销记录显示在这里。</p>';
  ['patch-count', 'issue-count'].forEach(id => { $(id).textContent = '0'; });
  ['metric-calls', 'metric-model', 'metric-rounds', 'metric-tokens', 'metric-elapsed'].forEach(id => {
    $(id).textContent = '—';
  });
  ['decision-bar', 'feedback-box', 'verdict-panel'].forEach(id => $(id).classList.add('hidden'));
  $('export').disabled = true;
  document.querySelectorAll('.expert').forEach(el => {
    el.className = 'expert';
    el.querySelector('.role-state').textContent = el.dataset.role === 'evidence' ? '按需' : '待命';
  });
}

function renderRounds(run) {
  const rounds = run.rounds || [];
  if (!rounds.length) {
    $('round-tabs').classList.add('hidden');
    $('changes').innerHTML = '<p class="empty">本任务未产生候选修改（例如只审稿模式或没有需修改的问题）。</p>';
    $('patch-count').textContent = '0';
    return;
  }
  const activeNumber = S.selectedRound && rounds.some(r => r.number === S.selectedRound)
    ? S.selectedRound
    : rounds.at(-1).number;
  S.selectedRound = activeNumber;
  const active = rounds.find(r => r.number === activeNumber) || rounds.at(-1);
  $('patch-count').textContent = active.draft.patches.length;
  $('round-tabs').classList.toggle('hidden', rounds.length <= 1);
  $('round-tabs').innerHTML = rounds.map(r => (
    `<button type="button" class="round-pill ${r.number === activeNumber ? 'active' : ''}" data-round="${r.number}">第 ${r.number} 轮</button>`
  )).join('');

  $('changes').innerHTML = (
    `<p class="micro">第 ${active.number} 轮 · ${esc(active.draft.summary)}</p>`
    + (active.draft.patches.map(p => (
      `<div class="patch">`
      + `<div class="patch-top"><span>原稿第 ${p.line} 行</span><span>${p.issue_ids.map(esc).join(', ')}</span></div>`
      + `<div class="patch-text patch-before">${esc(p.before)}</div>`
      + `<div class="patch-text patch-after">${esc(p.after)}</div>`
      + `<p class="patch-rationale">${esc(p.rationale)}</p>`
      + `</div>`
    )).join('') || '<p class="empty">本轮未生成行级补丁。</p>')
  );
}

function render(run) {
  $('offline-banner').classList.toggle('hidden', run.request.provider !== 'demo');
  $('status').textContent = STATUSES[run.status] || run.status;
  $('status').classList.toggle('warn', ['needs_author', 'failed', 'interrupted'].includes(run.status));
  $('route-summary').textContent = run.route ? run.route.reason : '主编先判断任务，再决定哪些专家参与。';
  $('focus-chips').innerHTML = (run.route?.focus || []).map(f => `<span class="chip">${esc(f)}</span>`).join('');

  const events = (run.events || []).filter(e => e.status !== 'working');
  $('trace').innerHTML = events.map(e => (
    `<div class="trace-item ${esc(e.status)}">`
    + `<b>${esc(NAMES[e.role] || e.role)}</b>`
    + `<span>${esc(e.summary)}</span>`
    + `</div>`
  )).join('');

  document.querySelectorAll('.expert').forEach(el => {
    const ev = [...(run.events || [])].reverse().find(x => x.role === el.dataset.role);
    const state = ev
      ? (ev.status === 'done' ? 'done' : ev.status)
      : (!['ready', 'running'].includes(run.status) ? 'skipped' : '');
    el.className = 'expert' + (state ? ' ' + state : '');
    el.querySelector('.role-state').textContent = ev
      ? ({ done: '完成', working: '进行中', skipped: '未调用', returned: '已退回', failed: '未完成' }[ev.status] || '')
      : (!['ready', 'running'].includes(run.status) ? '未调用' : '待命');
  });

  const m = run.metrics;
  $('metric-calls').textContent = m.expert_calls;
  $('metric-model').textContent = m.model_calls;
  $('metric-rounds').textContent = m.rounds;
  $('metric-tokens').textContent = run.request.provider === 'demo'
    ? '未调用模型'
    : (run.calls.some(c => c.input_tokens == null) ? '部分未返回' : `${m.input_tokens} / ${m.output_tokens}`);
  $('metric-elapsed').textContent = `${m.total_elapsed_ms ?? 0} ms`;

  $('call-details').innerHTML = (
    '<table><thead><tr><th>专家 / 阶段</th><th>模式 / 模型</th><th>输入字段</th><th>字符</th><th>耗时</th></tr></thead><tbody>'
    + (run.calls || []).map(c => (
      `<tr>`
      + `<td>${esc(NAMES[c.role] || c.role)}<br>${esc(c.stage)} · ${esc(c.status)}</td>`
      + `<td>${c.parallel ? '并行' : '顺序'}<br>${esc(c.model || c.mode)}</td>`
      + `<td>${esc((c.context_fields || []).join(' / '))}</td>`
      + `<td>${c.input_chars}</td>`
      + `<td>${c.elapsed_ms} ms</td>`
      + `</tr>`
    )).join('')
    + '</tbody></table>'
  );

  const issues = [...(run.review?.issues || []), ...(run.evidence?.issues || [])];
  $('issue-count').textContent = issues.length;
  $('issues').innerHTML = issues.map(item => {
    const d = run.plan?.decisions?.find(x => x.issue_id === item.id);
    const tags = [
      ...item.rule_ids.map(id => `<span class="chip">${esc(id)}</span>`),
      ...item.evidence_ids.map(id => `<span class="chip muted">证据</span>`),
    ].join(' ');
    return (
      `<article class="issue ${d && d.action === 'dismiss' ? 'dimmed' : ''}" id="issue-${esc(item.id)}">`
      + `<div class="issue-head"><span>${esc(NAMES[item.expert])} · L${item.line}</span><span class="tag">${esc(d ? CHOICES[d.action] : '待整理')}</span></div>`
      + `<h3>${esc(item.title)}</h3>`
      + (tags ? `<div class="chip-row">${tags}</div>` : '')
      + `<blockquote>${esc(item.quote)}</blockquote>`
      + `<p>${esc(item.explanation)}</p>`
      + `<p class="suggestion">${esc(item.suggestion)}</p>`
      + (d ? `<p class="disposition">主编：${esc(d.reason)}</p>` : '')
      + `<button type="button" class="text-button remember" data-issue="${esc(item.id)}">提炼为规则提案 ↗</button>`
      + `</article>`
    );
  }).join('') || '<div class="empty">' + (run.review ? '本次未发现需要处理的问题。' : '专家意见将在这里显示。') + '</div>';

  renderRounds(run);
  if ((run.rounds || []).length && !['ready', 'running'].includes(run.status)) {
    editorView('changes');
  }

  const latest = (run.rounds || []).at(-1);
  $('decision-bar').classList.toggle('hidden', !['awaiting_author', 'accepted', 'undone', 'discarded'].includes(run.status));
  $('accept').classList.toggle('hidden', run.status !== 'awaiting_author');
  $('discard').classList.toggle('hidden', run.status !== 'awaiting_author');
  $('undo').classList.toggle('hidden', run.status !== 'accepted');
  $('decision-note').textContent = run.status === 'accepted'
    ? `已采用并写入文稿（v${run.accepted_version || ''}）。可随时撤销本次修改。`
    : run.status === 'undone'
      ? '已恢复本次修改前的文稿版本。'
      : run.status === 'discarded'
        ? '已放弃这版修改，原稿保持不变。'
        : '复核已完成，原稿尚未更改；是否采用这一版？';
  $('feedback-box').classList.toggle('hidden', !['awaiting_author', 'needs_author', 'review_complete'].includes(run.status));
  $('export').disabled = !latest;

  const v = latest?.verdict;
  $('verdict-panel').classList.toggle('hidden', !v);
  if (v) {
    $('verdict').innerHTML = (
      `<p>${esc(v.summary)}</p>`
      + v.checks.map(c => (
        `<div class="closure"><b>${esc({ resolved: '已处理', unresolved: '未解决', needs_author: '需作者判断' }[c.status])}</b>`
        + `<span>${esc(issues.find(i => i.id === c.issue_id)?.title || c.issue_id)} · ${esc(c.reason)}</span></div>`
      )).join('')
      + (v.factual_alerts || []).map(a => `<p class="chip warn">${esc(a)}</p>`).join('')
      + (latest.draft.author_questions || []).map(q => `<p>需作者补充：${esc(q)}</p>`).join('')
    );
  }

  const retrievedHtml = (run.retrieved || []).map(h => (
    `<div class="evidence-card"><b>${esc(h.title)}</b> <small>· L${h.start_line}–${h.end_line} · BM25 ${h.score} · ${esc(h.evidence_id)}</small><pre>${esc(h.text)}</pre></div>`
  )).join('');
  const fbHtml = (run.attached_feedback || []).map(f => (
    `<div class="evidence-card"><b>附带归档意见 · ${esc(f.reviewer_id)}</b> <small>· ${esc(CLASSIFICATIONS[f.classification] || f.classification)}</small><pre>${esc(f.quote)}</pre></div>`
  )).join('');
  $('evidence-list').innerHTML = (retrievedHtml + fbHtml) || '<p class="empty">本次没有检索参考片段或附带归档意见。</p>';
  if (run.evidence?.missing_evidence?.length) {
    $('evidence-list').innerHTML += '<h3>缺口提示</h3>' + run.evidence.missing_evidence.map(t => `<p class="micro">${esc(t)}</p>`).join('');
  }

  if (run.error) {
    message(ERROR_MESSAGES[run.error] || run.error);
    $('trace').innerHTML += '<button type="button" id="retry" class="button secondary">从已保存阶段继续</button>';
    $('retry').onclick = () => safely(async () => {
      setBusy(true);
      await post('team/runs/' + run.id + '/execute');
      await poll(run.id);
    });
  }
}

async function poll(runId) {
  if (S.poll) clearTimeout(S.poll);
  const run = await api('team/runs/' + runId);
  S.run = run;
  render(run);
  if (['ready', 'running'].includes(run.status)) {
    S.poll = setTimeout(() => safely(() => poll(runId)), 350);
  } else {
    setBusy(false);
    await refreshWorkbench();
  }
}

async function loadVersions() {
  const docId = S.run?.request?.document_id || S.seed?.document?.id;
  if (!docId) {
    $('version-list').innerHTML = '<p class="empty">请先载入示例或创建一次协作任务，再查看文稿版本历史。</p>';
    return;
  }
  const versions = await api('documents/' + encodeURIComponent(docId) + '/versions');
  $('version-list').innerHTML = versions.map(v => (
    `<div class="version-card">`
    + `<b>v${v.version} · ${esc(v.title)}</b> <small>${v.lines} 行 · ${v.chars} 字符 · ${esc(v.created_at)}</small>`
    + `<pre>${esc(v.text)}</pre>`
    + `</div>`
  )).join('');
}

async function uploadToEditor(file, targetKind) {
  if (!file) return;
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 8192) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  }
  const res = await post('documents/upload', {
    filename: file.name,
    content_base64: btoa(binary),
    kind: targetKind,
  });
  if (targetKind === 'manuscript') {
    S.seed = null;
    $('title').value = res.document.title;
    $('manuscript').value = res.document.text;
    $('status').textContent = `已导入 (${res.document.id})`;
  } else {
    $('reference').value = res.document.text;
  }
  if (res.warnings?.length) {
    message('文件导入提示：' + res.warnings.join(' '));
  } else {
    message(`已导入「${file.name}」。`);
  }
}

async function decide(action) {
  if (!S.run) return;
  const body = { action, feedback: action === 'revise' ? $('feedback').value : '' };
  const result = await post('team/runs/' + S.run.id + '/decision', body);
  S.run = result;
  render(result);
  message('');
  if (action === 'revise') {
    setBusy(true);
    await post('team/runs/' + result.id + '/execute');
    await poll(result.id);
    $('feedback').value = '';
  } else {
    if (action === 'accept' || action === 'undo') {
      const doc = await api('documents/' + result.request.document_id);
      $('manuscript').value = doc.text;
      S.seed = null;
    }
    await refreshWorkbench();
  }
}

// ---------- Tab 2: Feedback & Ingestion ----------
async function loadFeedbackTab() {
  const [feedback, sources, papers] = await Promise.all([api('feedback'), api('sources'), api('papers')]);
  S.feedback = feedback;
  S.papers = papers;
  $('feedback-count').textContent = feedback.length;
  const sourceById = Object.fromEntries(sources.map(s => [s.id, s]));
  $('feedback-items').innerHTML = [...feedback].reverse().map(item => {
    const src = sourceById[item.source_id];
    const latestClass = item.corrections?.length ? item.corrections.at(-1).classification : item.classification;
    const isOneOff = latestClass === 'one_off_edit';
    return (
      `<article class="stack-item" data-fb="${esc(item.id)}">`
      + `<div class="stack-item-head">`
      + `<span><b>${esc(item.reviewer_id)}</b> (${esc(item.reviewer_role)}) · ${esc(src?.filename || item.source_kind)} · ${item.paper_id ? esc(item.paper_id) : '全局'}</span>`
      + `<span class="chip ${isOneOff ? 'muted' : ''}">${esc(CLASSIFICATIONS[latestClass] || latestClass)}</span>`
      + `</div>`
      + `<blockquote>${esc(item.quote)}</blockquote>`
      + (src?.warnings?.length ? `<p class="micro">来源提示：${esc(src.warnings.join('；'))}</p>` : '')
      + `<div class="actions-row">`
      + `<button type="button" class="button secondary fb-send-work" data-id="${esc(item.id)}">送入协作工作台</button>`
      + `<button type="button" class="button primary fb-draft-rule" data-id="${esc(item.id)}" ${isOneOff ? 'disabled title="一次性修改不能直接转为长期规则，请先重分类"' : ''}>据此起草规则提案</button>`
      + `</div>`
      + `<details class="sub-box"><summary>纠正分类 / 补充说明（只追加，不覆盖原话）</summary>`
      + `<div class="form-pair">`
      + `<select class="corr-class">${Object.entries(CLASSIFICATIONS).map(([k, v]) => `<option value="${k}" ${k === latestClass ? 'selected' : ''}>${v}</option>`).join('')}</select>`
      + `<input class="corr-reason" placeholder="补充原因（必填）">`
      + `</div>`
      + `<div class="actions-row"><button type="button" class="button secondary fb-correct" data-id="${esc(item.id)}" data-sha="${esc(item.sha256)}">追加纠错记录</button></div>`
      + `</details>`
      + `</article>`
    );
  }).join('') || '<p class="empty">还没有归档意见。请从左侧粘贴反馈或上传批注文件。</p>';
}

// ---------- Tab 3: Memory Governance ----------
async function loadMemoryTab() {
  const [rules, proposals, papers] = await Promise.all([api('rules'), api('proposals'), api('papers')]);
  S.rules = rules;
  S.proposals = proposals;
  S.papers = papers;
  const closed = new Set(['approved', 'applied', 'rejected', 'deferred', 'synced', 'sync_pending', 'sync_conflict']);
  const openProps = proposals.filter(p => !closed.has(p.status));
  $('proposal-count').textContent = openProps.length;
  $('kb-rule-count').textContent = rules.length;

  $('paper-profile-list').innerHTML = papers.map(p => (
    `<div><code>${esc(p.paper_id)}</code> · ${esc(p.title || '未命名')} · ${esc(p.research_type || '—')} / ${esc(p.venue || '—')}</div>`
  )).join('') || '<div>暂无已登记论文档案。</div>';

  $('proposal-list').innerHTML = openProps.map(p => (
    `<article class="stack-item" data-proposal="${esc(p.proposal_id)}">`
    + `<div class="stack-item-head"><span><b>${esc(p.after.id)}</b> · ${esc(p.operation)} · r${p.revision}</span><span><code>${esc(p.proposal_hash.slice(0, 14))}…</code></span></div>`
    + `<h3>${esc(p.after.short_title)}</h3>`
    + `<p>${esc(p.after.statement)}</p>`
    + `<div class="actions-row">`
    + `<button type="button" class="button primary prop-approve" data-id="${esc(p.proposal_id)}" data-hash="${esc(p.proposal_hash)}">批准此版本</button>`
    + `<button type="button" class="button secondary prop-defer" data-id="${esc(p.proposal_id)}">暂缓</button>`
    + `<button type="button" class="button plain prop-reject" data-id="${esc(p.proposal_id)}">拒绝</button>`
    + `<button type="button" class="text-button prop-diff-btn" data-id="${esc(p.proposal_id)}">查看完整差异</button>`
    + `</div>`
    + `<pre class="diff-box hidden" id="diff-${esc(p.proposal_id)}"></pre>`
    + `<div class="actions-row"><input class="prop-chat-input" placeholder="补充修订意见（先更新草案，再单独批准）"><button type="button" class="button secondary prop-chat-btn" data-id="${esc(p.proposal_id)}">讨论并更新草案</button></div>`
    + `</article>`
  )).join('') || '<p class="empty">当前没有待审批的规则提案。</p>';

  $('kb-rule-list').innerHTML = rules.map(r => (
    `<article class="stack-item">`
    + `<div class="stack-item-head"><span><code>${esc(r.id)}</code> · v${r.version} · ${esc(r.check_method)}</span><span class="chip ${r.status === 'active' ? '' : 'muted'}">${esc(r.status)}</span></div>`
    + `<h3>${esc(r.short_title)}</h3>`
    + `<p>${esc(r.statement)}</p>`
    + `<p class="micro">作用域：${esc((r.scope.paper_ids || []).join(', ') || '全局论文')} | 章节：${esc((r.scope.sections || []).join(', ') || '全部')}${r.pattern ? ' | 检查：' + esc(r.pattern) : ''}</p>`
    + `<div class="actions-row">`
    + `<button type="button" class="button secondary kb-amend" data-id="${esc(r.id)}">发起修订提案</button>`
    + `<button type="button" class="button plain kb-deactivate" data-id="${esc(r.id)}">发起停用提案</button>`
    + `<button type="button" class="text-button kb-history" data-id="${esc(r.id)}">查看版本历史</button>`
    + `</div>`
    + `<div class="micro-list hidden" id="hist-${esc(r.id)}"></div>`
    + `</article>`
  )).join('') || '<p class="empty">暂无规则记录。</p>';

  await runScopePreview();
}

async function runScopePreview() {
  const bundle = await post('studio/context-preview', {
    paper_id: $('scope-paper').value.trim() || 'demo-paper',
    section: $('scope-section').value.trim(),
    task: $('scope-task').value,
  });
  const rules = bundle.rules || [];
  const excluded = bundle.excluded_rules || [];
  $('scope-preview-output').innerHTML = (
    `<p><b>生效规则 ${rules.length} 条</b>（字符预算 ${bundle.budget.used_rule_chars} / ${bundle.budget.max_rule_chars}，完整性：${bundle.complete ? '完整' : '存在未解决项'}）</p>`
    + (rules.length
      ? `<ul>${rules.map(r => `<li><code>${esc(r.id)}</code> v${r.version} · ${esc(r.title)}（${esc(r.why_loaded)}）</li>`).join('')}</ul>`
      : '<p class="micro">当前筛选下没有命中规则。</p>')
    + (excluded.length
      ? `<details><summary>未加载规则（${excluded.length}）</summary><ul>${excluded.map(ex => `<li><code>${esc(ex.rule_id)}</code>：${esc(ex.reason)}</li>`).join('')}</ul></details>`
      : '')
  );
}

// ---------- Tab 5: Evaluation ----------
async function loadEvaluationTab() {
  const data = await api('studio/eval-summary');
  const off = data.offline_coordination;
  $('live-eval-badge').textContent = '真实模型对照：未运行';
  let html = '';
  if (off && off.cases) {
    html += `<p><b>离线状态机评测（${off.passed}/${off.total} 通过 · 确定性调度用例，非写作质量评分）</b></p>`;
    html += '<table class="eval-table"><thead><tr><th>用例</th><th>状态</th><th>结果</th><th>调用次数</th><th>修改轮数</th><th>涉及角色</th></tr></thead><tbody>';
    html += off.cases.map(c => (
      `<tr><td><code>${esc(c.case)}</code></td><td>${esc(c.status)}</td><td>${c.passed ? '通过' : '失败'}</td><td>${c.expert_calls}</td><td>${c.rounds}</td><td>${esc((c.roles || []).join(', '))}</td></tr>`
    )).join('');
    html += '</tbody></table>';
  } else {
    html += '<p class="micro">未找到预生成离线评测报告，可运行下方 <code>evals/team_offline.py</code> 生成。</p>';
  }
  if (data.development_cases?.length) {
    html += '<p class="spaced-top"><b>合成开发评测集（6 个中英文案例 · 需配置真实模型后执行 <code>team_live.py</code>）</b></p>';
    html += '<table class="eval-table"><thead><tr><th>案例</th><th>任务</th><th>章节</th><th>目标</th><th>核对要点</th></tr></thead><tbody>';
    html += data.development_cases.map(c => (
      `<tr><td><code>${esc(c.id)}</code></td><td>${esc(c.task)}</td><td>${esc(c.section)}</td><td>${esc(c.goal)}</td><td>${esc(c.rubric)}</td></tr>`
    )).join('');
    html += '</tbody></table>';
  }
  $('eval-offline-summary').innerHTML = html;
}

// ---------- Two-Step Proposal Dialog ----------
function openProposalDialog(prefill = {}) {
  $('proposal-step-edit').classList.remove('hidden');
  $('proposal-step-approve').classList.add('hidden');
  S.pendingProposal = null;
  $('memory-id').value = prefill.id || ('rule-' + Date.now().toString(36));
  $('memory-op').value = prefill.operation || 'create';
  $('memory-title').value = prefill.title || '';
  $('memory-text').value = prefill.statement || '';
  $('memory-paper').value = prefill.paper_ids?.join(', ') ?? $('paper-id').value;
  $('memory-section').value = prefill.sections?.join(', ') || '';
  $('memory-severity').value = prefill.severity === 'must' ? 'must' : 'warn';
  $('memory-pattern').value = prefill.pattern || '';
  $('memory-feedback-ids').value = (prefill.feedback_ids || []).join(',');
  $('memory-dialog').showModal();
}

// ---------- Event Wiring ----------
$('connect-button').onclick = () => safely(async () => {
  await initialize($('token-input').value.trim());
  message('');
});

document.querySelectorAll('.nav').forEach(btn => {
  btn.onclick = () => switchTab(btn.dataset.tab);
});
document.querySelectorAll('.editor-tab').forEach(btn => {
  btn.onclick = () => editorView(btn.dataset.view);
});

$('provider').onchange = () => {
  const real = $('provider').value === 'responses';
  $('consent-row').classList.toggle('hidden', !real);
  $('offline-banner').classList.toggle('hidden', real);
  $('mode-note').textContent = real
    ? '每位专家使用独立 Responses API 调用。模型与密钥由本机环境变量读取。'
    : '离线模式回放预设规则与已批准的固定词句规则，不调用远程模型。';
};

['paper-id', 'section', 'task'].forEach(id => {
  $(id).addEventListener('change', () => safely(refreshContextPreview));
});

$('attached-feedback-list').addEventListener('change', e => {
  const box = e.target.closest('.attach-fb-box');
  if (!box) return;
  if (box.checked) S.attachedFeedbackIds.add(box.dataset.fbId);
  else S.attachedFeedbackIds.delete(box.dataset.fbId);
});

$('demo').onclick = () => safely(async () => {
  message('');
  const scenario = $('demo-case').value;
  const d = await post('team/demo', { scenario });
  S.seed = d;
  S.run = null;
  $('title').value = d.document.title;
  $('manuscript').value = d.document.text;
  $('goal').value = d.request.goal;
  $('paper-id').value = d.request.paper_id;
  $('section').value = d.request.section;
  $('reference').value = '';
  $('provider').value = 'demo';
  $('task').value = d.request.task;
  $('provider').onchange();
  $('status').textContent = '示例已载入';
  editorView('original');
  resetOutput();
  await refreshWorkbench();
});

$('manuscript-file').onchange = e => safely(async () => {
  const file = e.target.files?.[0];
  e.target.value = '';
  await uploadToEditor(file, 'manuscript');
});

$('reference-file').onchange = e => safely(async () => {
  const file = e.target.files?.[0];
  e.target.value = '';
  await uploadToEditor(file, $('reference-kind').value);
});

$('start').onclick = () => safely(async () => {
  if (S.busy) return;
  if (!$('manuscript').value.trim() || !$('goal').value.trim()) {
    throw new Error('请先填写文稿正文与本次修改目标。');
  }
  message('');
  resetOutput();
  setBusy(true);
  try {
    let doc = S.seed?.document;
    if (!doc || doc.text !== $('manuscript').value || doc.title !== $('title').value) {
      doc = await post('documents', {
        title: $('title').value || '论文草稿',
        text: $('manuscript').value,
        kind: 'manuscript',
      });
    }
    const refs = S.seed ? [S.seed.reference_id] : [];
    if ($('reference').value.trim()) {
      const ref = await post('documents', {
        title: '本次提供的参考材料',
        text: $('reference').value,
        kind: $('reference-kind').value,
      });
      refs.push(ref.id);
    }
    const request = {
      document_id: doc.id,
      reference_ids: refs,
      feedback_ids: [...S.attachedFeedbackIds],
      goal: $('goal').value,
      paper_id: $('paper-id').value.trim() || 'demo-paper',
      section: $('section').value.trim() || 'Introduction',
      task: $('task').value,
      provider: $('provider').value,
      consent_to_remote: $('consent').checked,
      max_rounds: Number($('rounds').value),
    };
    const run = await post('team/runs', request);
    S.run = run;
    render(run);
    await post('team/runs/' + run.id + '/execute');
    await poll(run.id);
  } catch (err) {
    setBusy(false);
    throw err;
  }
});

$('round-tabs').onclick = e => {
  const btn = e.target.closest('[data-round]');
  if (!btn || !S.run) return;
  S.selectedRound = Number(btn.dataset.round);
  renderRounds(S.run);
};

['accept', 'discard', 'undo', 'revise'].forEach(id => {
  $(id).onclick = () => safely(() => decide(id));
});

$('export').onclick = () => safely(async () => {
  if (!S.run) return;
  const response = await fetch('/api/team/runs/' + S.run.id + '/export', { credentials: 'same-origin' });
  if (!response.ok) throw new Error('导出失败');
  const url = URL.createObjectURL(await response.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = 'paperrule-revision.tex';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

$('history').onclick = e => {
  const btn = e.target.closest('[data-run]');
  if (!btn || S.busy) return;
  safely(async () => {
    const r = await api('team/runs/' + btn.dataset.run);
    S.run = r;
    S.seed = null;
    S.selectedRound = null;
    $('manuscript').value = r.manuscript.text;
    $('title').value = r.manuscript.title;
    $('goal').value = r.request.goal;
    $('paper-id').value = r.request.paper_id;
    $('section').value = r.request.section;
    $('provider').value = r.request.provider;
    $('task').value = r.request.task;
    $('provider').onchange();
    render(r);
    await refreshContextPreview();
    if (r.status === 'running') {
      setBusy(true);
      await poll(r.id);
    }
  });
};

$('add-memory').onclick = () => openProposalDialog();
$('memory-new-btn').onclick = () => openProposalDialog();
$('memory-close').onclick = () => $('memory-dialog').close();

$('rules').onclick = e => {
  const btn = e.target.closest('[data-rule]');
  if (!btn) return;
  safely(async () => {
    const all = await api('rules');
    const rule = all.find(r => r.id === btn.dataset.rule);
    if (rule) {
      openProposalDialog({
        id: rule.id,
        operation: 'amend',
        title: rule.short_title,
        statement: rule.statement,
        paper_ids: rule.scope.paper_ids,
        sections: rule.scope.sections,
        severity: rule.severity,
        pattern: rule.pattern,
      });
    }
  });
};

$('issues').onclick = e => {
  const btn = e.target.closest('[data-issue]');
  if (!btn) return;
  const issues = [...(S.run?.review?.issues || []), ...(S.run?.evidence?.issues || [])];
  const issue = issues.find(i => i.id === btn.dataset.issue);
  if (issue) {
    openProposalDialog({
      title: issue.title,
      statement: issue.suggestion,
      paper_ids: [$('paper-id').value.trim()].filter(Boolean),
      sections: [$('section').value.trim()].filter(Boolean),
    });
  }
};

$('memory-form').onsubmit = e => {
  e.preventDefault();
  safely(async () => {
    const splitCsv = raw => raw.split(',').map(s => s.trim()).filter(Boolean);
    const fbRaw = $('memory-feedback-ids').value.trim();
    const res = await post('team/memory', {
      id: $('memory-id').value.trim(),
      title: $('memory-title').value.trim(),
      statement: $('memory-text').value.trim(),
      paper_ids: splitCsv($('memory-paper').value),
      sections: splitCsv($('memory-section').value),
      severity: $('memory-severity').value,
      pattern: $('memory-pattern').value.trim(),
      operation: $('memory-op').value,
      feedback_ids: fbRaw ? fbRaw.split(',') : [],
    });
    S.pendingProposal = res.proposal;
    $('prop-confirm-id').textContent = res.proposal.proposal_id;
    $('prop-confirm-hash').textContent = res.proposal.proposal_hash;
    $('prop-confirm-diff').textContent = res.diff || '(无文本差异)';
    $('proposal-step-edit').classList.add('hidden');
    $('proposal-step-approve').classList.remove('hidden');
  });
};

$('prop-keep-pending').onclick = () => safely(async () => {
  $('memory-dialog').close();
  await Promise.all([refreshWorkbench(), loadMemoryTab()]);
  message('已生成待审提案（当前尚未生效），可在「规则记忆」页讨论并批准。');
});

$('prop-approve-now').onclick = () => safely(async () => {
  if (!S.pendingProposal) return;
  await post(`proposals/${encodeURIComponent(S.pendingProposal.proposal_id)}/approve`, {
    proposal_hash: S.pendingProposal.proposal_hash,
  });
  $('memory-dialog').close();
  await Promise.all([refreshWorkbench(), loadMemoryTab()]);
  message('规则提案已按精确哈希批准并生效。');
});

// Feedback tab events
$('source-import-form').onsubmit = e => {
  e.preventDefault();
  safely(async () => {
    const file = $('src-file').files?.[0];
    const text = $('src-text').value.trim();
    if (!file && !text) throw new Error('请粘贴反馈文本或选择一个上传文件。');
    let filename = 'pasted-feedback.txt';
    let bytes;
    if (file) {
      filename = file.name;
      bytes = new Uint8Array(await file.arrayBuffer());
    } else {
      bytes = new TextEncoder().encode(text);
    }
    let binary = '';
    for (let i = 0; i < bytes.length; i += 8192) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    }
    const res = await post('sources', {
      filename,
      content_base64: btoa(binary),
      reviewer_id: $('src-reviewer').value.trim() || 'author',
      reviewer_role: $('src-role').value,
      paper_id: $('src-paper').value.trim() || null,
      kind: $('src-kind').value,
    });
    $('src-text').value = '';
    $('src-file').value = '';
    await loadFeedbackTab();
    renderAttachedFeedback();
    message(`已归档来源 ${res.source.id}，提取出 ${res.feedback.length} 条意见。`);
  });
};

$('pair-import-form').onsubmit = e => {
  e.preventDefault();
  safely(async () => {
    const beforeFile = $('pair-before').files?.[0];
    const afterFile = $('pair-after').files?.[0];
    if (!beforeFile || !afterFile) throw new Error('请同时选择改稿前后文件。');
    const encode = async f => {
      const bytes = new Uint8Array(await f.arrayBuffer());
      let b = '';
      for (let i = 0; i < bytes.length; i += 8192) b += String.fromCharCode(...bytes.subarray(i, i + 8192));
      return btoa(b);
    };
    const res = await post('revision-pairs', {
      before_filename: beforeFile.name,
      after_filename: afterFile.name,
      before_content_base64: await encode(beforeFile),
      after_content_base64: await encode(afterFile),
      paper_id: $('pair-paper').value.trim() || null,
    });
    $('pair-before').value = '';
    $('pair-after').value = '';
    await loadFeedbackTab();
    message(`已导入改稿前后对照（${res.diff_source}）。`);
  });
};

$('refresh-feedback').onclick = () => safely(loadFeedbackTab);

$('feedback-items').onclick = e => {
  const sendBtn = e.target.closest('.fb-send-work');
  if (sendBtn) {
    S.attachedFeedbackIds.add(sendBtn.dataset.id);
    renderAttachedFeedback();
    switchTab('work');
    message('已将该条归档意见附带到协作工作台（可在左侧「论文、章节与已归档意见」中查看）。');
    return;
  }
  const draftBtn = e.target.closest('.fb-draft-rule');
  if (draftBtn) {
    const item = S.feedback.find(f => f.id === draftBtn.dataset.id);
    if (!item) return;
    openProposalDialog({
      title: item.quote.slice(0, 48),
      statement: item.quote,
      paper_ids: item.paper_id ? [item.paper_id] : [],
      sections: item.location?.section && !item.location.section.startsWith('line-') ? [item.location.section] : [],
      feedback_ids: [item.id],
    });
    return;
  }
  const corrBtn = e.target.closest('.fb-correct');
  if (corrBtn) {
    const card = corrBtn.closest('.stack-item');
    const reason = card.querySelector('.corr-reason').value.trim();
    const classification = card.querySelector('.corr-class').value;
    if (!reason) {
      message('请填写纠错或重分类原因。');
      return;
    }
    safely(async () => {
      await post(`feedback/${encodeURIComponent(corrBtn.dataset.id)}/corrections`, {
        expected_sha256: corrBtn.dataset.sha,
        classification,
        reason,
      });
      await loadFeedbackTab();
      message('已追加纠错记录。');
    });
  }
};

// Memory tab events
$('preview-scope-btn').onclick = () => safely(runScopePreview);
$('paper-profile-form').onsubmit = e => {
  e.preventDefault();
  safely(async () => {
    await post('papers', {
      paper_id: $('prof-id').value.trim(),
      title: $('prof-title').value.trim(),
      research_type: $('prof-type').value.trim(),
      venue: $('prof-venue').value.trim(),
      article_type: $('prof-article').value.trim(),
    });
    $('prof-id').value = '';
    $('prof-title').value = '';
    await Promise.all([refreshWorkbench(), loadMemoryTab()]);
    message('已保存论文档案。');
  });
};

$('proposal-list').onclick = e => {
  const approveBtn = e.target.closest('.prop-approve');
  if (approveBtn) {
    safely(async () => {
      await post(`proposals/${encodeURIComponent(approveBtn.dataset.id)}/approve`, {
        proposal_hash: approveBtn.dataset.hash,
      });
      await Promise.all([refreshWorkbench(), loadMemoryTab()]);
      message('提案已批准生效。');
    });
    return;
  }
  const deferBtn = e.target.closest('.prop-defer');
  if (deferBtn) {
    safely(async () => {
      await post(`proposals/${encodeURIComponent(deferBtn.dataset.id)}/defer`, { reason: '暂缓处理' });
      await loadMemoryTab();
    });
    return;
  }
  const rejectBtn = e.target.closest('.prop-reject');
  if (rejectBtn) {
    safely(async () => {
      await post(`proposals/${encodeURIComponent(rejectBtn.dataset.id)}/reject`, { reason: '不采纳' });
      await loadMemoryTab();
    });
    return;
  }
  const diffBtn = e.target.closest('.prop-diff-btn');
  if (diffBtn) {
    safely(async () => {
      const box = $('diff-' + diffBtn.dataset.id);
      if (!box.classList.contains('hidden')) {
        box.classList.add('hidden');
        return;
      }
      const data = await api(`proposals/${encodeURIComponent(diffBtn.dataset.id)}/diff`);
      box.textContent = data.diff || '(无文本差异)';
      box.classList.remove('hidden');
    });
    return;
  }
  const chatBtn = e.target.closest('.prop-chat-btn');
  if (chatBtn) {
    const card = chatBtn.closest('.stack-item');
    const text = card.querySelector('.prop-chat-input').value.trim();
    if (!text) return;
    safely(async () => {
      await post(`proposals/${encodeURIComponent(chatBtn.dataset.id)}/chat`, { message: text });
      await loadMemoryTab();
      message('已记录讨论；如需修改内容可点击对应规则发起修订。');
    });
  }
};

$('kb-rule-list').onclick = e => {
  const amendBtn = e.target.closest('.kb-amend');
  if (amendBtn) {
    const rule = S.rules.find(r => r.id === amendBtn.dataset.id);
    if (rule) {
      openProposalDialog({
        id: rule.id,
        operation: 'amend',
        title: rule.short_title,
        statement: rule.statement,
        paper_ids: rule.scope.paper_ids,
        sections: rule.scope.sections,
        severity: rule.severity,
        pattern: rule.pattern,
      });
    }
    return;
  }
  const deactBtn = e.target.closest('.kb-deactivate');
  if (deactBtn) {
    const rule = S.rules.find(r => r.id === deactBtn.dataset.id);
    if (rule) {
      openProposalDialog({
        id: rule.id,
        operation: 'deactivate',
        title: rule.short_title,
        statement: rule.statement,
        paper_ids: rule.scope.paper_ids,
        sections: rule.scope.sections,
        severity: rule.severity,
        pattern: rule.pattern,
      });
    }
    return;
  }
  const histBtn = e.target.closest('.kb-history');
  if (histBtn) {
    safely(async () => {
      const box = $('hist-' + histBtn.dataset.id);
      if (!box.classList.contains('hidden')) {
        box.classList.add('hidden');
        return;
      }
      const versions = await api(`rules/${encodeURIComponent(histBtn.dataset.id)}/history`);
      box.innerHTML = versions.map(v => (
        `<div class="excluded-row">v${v.version} (${esc(v.status)}) · ${esc(v.short_title)} — ${esc(v.statement)} `
        + `<button type="button" class="text-button revert-btn" data-id="${esc(v.id)}" data-ver="${v.version}">发起回退提案</button></div>`
      )).join('');
      box.classList.remove('hidden');
    });
    return;
  }
  const revBtn = e.target.closest('.revert-btn');
  if (revBtn) {
    safely(async () => {
      await post(`rules/${encodeURIComponent(revBtn.dataset.id)}/revert`, { version: Number(revBtn.dataset.ver) });
      await loadMemoryTab();
      message('已创建版本回退提案，请在上方「待审提案与讨论」批准后生效。');
    });
  }
};

// Design & Eval tab events
$('load-source').onclick = () => safely(async () => {
  const data = await api('team/implementation');
  $('source-cards').innerHTML = data.map(s => (
    `<details><summary>${esc(s.title)} · <code>${esc(s.path)}</code></summary><pre>${esc(s.code)}</pre></details>`
  )).join('');
  $('source-cards').querySelector('details')?.setAttribute('open', '');
});

$('run-regression-btn').onclick = () => safely(async () => {
  const report = await post('regression/runs', { paper_id: $('reg-paper-filter').value.trim() });
  $('regression-output').innerHTML = (
    `<p><b>回归结果：${esc(report.status)}</b> · 总计 ${report.total} · 通过 ${report.passed} · 失败 ${report.failed} · 未审查 ${report.unavailable}</p>`
    + (report.cases?.length
      ? '<table class="eval-table"><thead><tr><th>案例</th><th>规则</th><th>状态</th><th>说明</th></tr></thead><tbody>'
        + report.cases.map(c => `<tr><td><code>${esc(c.case_id)}</code></td><td><code>${esc(c.rule_id)}</code></td><td>${esc(c.status)}</td><td>${esc(c.reason || '')}</td></tr>`).join('')
        + '</tbody></table>'
      : '<p class="micro">当前记忆库中没有保存回归案例，可在原版或通过 API 添加案例后运行。</p>')
  );
});

if (location.pathname === '/showcase') {
  switchTab('design');
}
safely(() => initialize());
