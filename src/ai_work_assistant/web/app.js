/* ai-work-assistant 前端逻辑
 *
 * 无构建依赖的原生脚本，按视图分节：
 *   1) 基础工具与请求层   2) 视图切换与全局轮询   3) 职位搜索（队列）
 *   4) 职位库             5) 简历与事实库         6) 改写工作台
 *   7) 设置（LLM/站点/参数/提示词/日志）
 *
 * 队列展示有一条硬规则：**排队中**与**执行中**必须是不同文案与配色，
 * 绝不能把 queued 显示成「执行中」。
 */
'use strict';

/* ================= 1. 基础工具与请求层 ================= */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ESCAPE = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
function esc(value) {
  return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (ch) => ESCAPE[ch]);
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'html') node.innerHTML = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of [].concat(children)) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === 'object' ? child : document.createTextNode(String(child)));
  }
  return node;
}

function fmtTime(iso, withSeconds = true) {
  if (!iso) return '-';
  const date = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
  if (Number.isNaN(date.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}${withSeconds ? ':' + pad(date.getSeconds()) : ''}`;
}

function fmtAge(iso) {
  if (!iso) return '无记录';
  const date = new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z');
  const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return `${seconds} 秒前`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} 小时前`;
  return `${Math.round(seconds / 86400)} 天前`;
}

function fmtMoney(job) {
  if (job.salary_text) return job.salary_text;
  if (job.salary_min || job.salary_max) {
    const k = (v) => Math.round(v / 1000);
    return `${k(job.salary_min)}-${k(job.salary_max)}k`;
  }
  return '面议';
}

/** 给（可能是 multiple 的）select 赋值。 */
function setSelect(select, value) {
  if (!select) return;
  if (select.multiple) {
    const wanted = String(value || '').split(',').filter(Boolean);
    Array.from(select.options).forEach((option) => {
      option.selected = wanted.includes(option.value);
    });
  } else {
    select.value = value || '';
  }
}

function debounce(fn, ms = 300) {  let timer = 0;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value === null || value === undefined || value === '' || value === false) continue;
    search.set(key, Array.isArray(value) ? value.join(',') : String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

/** 统一请求层：非 2xx 时抛出后端给出的中文错误（detail.error）。 */

// 每个请求都必须有硬超时：后端要等 LLM 和浏览器，一旦卡住，没有上限的 fetch
// 会让按钮永远转圈，用户只能刷新页面。按端点分级——一刀切的短超时会误杀慢接口，
// 一刀切的长超时又让普通查询卡在半分钟以上。数值只在这一处维护。
const TIMEOUT_TIERS = [
  { match: /^\/api\/(rewrites|llm)\b/, ms: 300000, why: '改写 / LLM 连通测试' },
  { match: /^\/api\/jobs\/(paste|analyze-text|match)\b/, ms: 180000, why: 'JD 解析' },
  { match: /^\/api\/jobs\/\d+\/(analyze|detail)$/, ms: 180000, why: '单职位分析 / 抓详情' },
  { match: /^\/api\/resumes\//, ms: 180000, why: '简历上传解析' },
  { match: /^\/api\/sites\/[^/]+\/(check|reload)$/, ms: 120000, why: '登录态检查要开浏览器' },
];
const DEFAULT_TIMEOUT_MS = 30000;

function timeoutFor(path) {
  const clean = String(path || '').split('?')[0];
  const tier = TIMEOUT_TIERS.find((t) => t.match.test(clean));
  return tier ? tier.ms : DEFAULT_TIMEOUT_MS;
}

async function api(path, options = {}) {
  const { method = 'GET', body, form, silent, timeoutMs } = options;
  const limit = timeoutMs || timeoutFor(path);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), limit);
  const init = { method, headers: {}, signal: controller.signal };
  if (form) {
    init.body = form;
  } else if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (exc) {
    if (exc && (exc.name === 'AbortError' || exc.name === 'TimeoutError')) {
      throw new Error(`请求超时（${Math.round(limit / 1000)} 秒）：后端未在限定时间内响应，请查看「系统」页日志`);
    }
    throw new Error(`网络请求失败：${exc}`);
  } finally {
    clearTimeout(timer);
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text.slice(0, 400) };
    }
  }
  if (!response.ok) {
    const detail = data && data.detail ? data.detail : {};
    const message = (detail && detail.error) || (typeof detail === 'string' ? detail : '') || `HTTP ${response.status}`;
    const extra = Array.isArray(detail.items)
      ? '：' + detail.items.map((i) => `${i.loc || ''} ${i.msg || ''}`.trim()).join('；')
      : '';
    const error = new Error(message + extra);
    error.status = response.status;
    throw error;
  }
  if (!silent && ['POST', 'PATCH', 'PUT', 'DELETE'].includes(method)) {
    // 写操作留痕到控制台，便于配合 /api/system/logs 对账
    console.debug('[api]', method, path, body ? '(json)' : form ? '(form)' : '');
  }
  return data;
}

let toastTimer = 0;
function toast(message, kind = 'ok', ms = 4200) {
  const node = $('#toast');
  node.hidden = false;
  node.className = `toast ${kind === 'err' ? 'err' : kind === 'ok' ? 'ok' : ''}`;
  node.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, ms);
}

function fail(exc) {
  console.error(exc);
  toast((exc && exc.message) || String(exc), 'err', 8000);
}

/* ---------- 弹窗与确认 ---------- */

const modalBox = $('#modal');
let modalText = '';

function openModal(title, node, { text = '' } = {}) {
  modalText = text;
  $('#modal-title').textContent = title;
  const body = $('#modal-body');
  body.innerHTML = '';
  body.className = node instanceof Node ? '' : 'pad';
  if (typeof node === 'string') body.innerHTML = node;
  else body.appendChild(node);
  modalBox.hidden = false;
}
function closeModal() {
  modalBox.hidden = true;
  $('#modal-body').innerHTML = '';
}
$('#modal-close').addEventListener('click', closeModal);
$('#modal-ok').addEventListener('click', closeModal);
modalBox.addEventListener('click', (event) => {
  if (event.target === modalBox) closeModal();
});
$('#modal-copy').addEventListener('click', async () => {
  const value = modalText || $('#modal-body').innerText;
  try {
    await navigator.clipboard.writeText(value);
    toast('已复制到剪贴板');
  } catch {
    toast('浏览器不允许直接复制，请手动选择文本', 'err');
  }
});

const confirmBox = $('#confirm-modal');
let confirmResolve = null;
function askConfirm(title, message) {
  return new Promise((resolve) => {
    confirmResolve = resolve;
    $('#confirm-title').textContent = title;
    $('#confirm-body').textContent = message;
    confirmBox.hidden = false;
  });
}
function settleConfirm(value) {
  confirmBox.hidden = true;
  if (confirmResolve) confirmResolve(value);
  confirmResolve = null;
}
$('#confirm-yes').addEventListener('click', () => settleConfirm(true));
$('#confirm-no').addEventListener('click', () => settleConfirm(false));
$('#confirm-close').addEventListener('click', () => settleConfirm(false));

/* ================= 2. 视图切换与全局轮询 ================= */

const TITLES = { search: '职位搜索', jobs: '职位库', resume: '简历', workbench: '改写工作台', settings: '设置' };
const LOADERS = {};
let currentView = 'search';

const S = {
  sites: [],
  cities: [],
  resumes: [],
  resumeId: null,
  profile: null,
  profileDirty: false,
  jobs: [],
  total: 0,
  limit: 60,
  offset: 0,
  rewriteId: null,
  providers: [],
  editProvider: 0,
  editPrompt: '',
  activeRuns: 0,
};

let switching = false;
async function switchView(name) {
  if (!TITLES[name] || switching) return;
  if (currentView === 'resume' && S.profileDirty && name !== 'resume') {
    const keep = await askConfirm('有未保存的事实修改', '离开「简历」页会丢弃未保存的事实库编辑。要先保存吗？');
    if (keep) {
      try {
        $('#save-profile').click();
      } catch (exc) {
        console.error(exc);
      }
    }
    S.profileDirty = false;
  }
  switching = true;
  currentView = name;
  $$('#nav button').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.view === name);
    btn.disabled = true;
  });
  $$('main .view').forEach((section) => {
    section.hidden = section.dataset.view !== name;
  });
  $('#view-title').textContent = TITLES[name];
  try {
    const loader = LOADERS[name];
    if (loader) await loader();
  } catch (exc) {
    fail(exc);
  } finally {
    $$('#nav button').forEach((btn) => (btn.disabled = false));
    switching = false;
  }
}

$('#nav').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-view]');
  if (btn) switchView(btn.dataset.view);
});

async function refreshBadges() {
  try {
    const [queue, providers] = await Promise.all([api('/api/jobs/queue'), api('/api/llm/providers')]);
    const badge = $('#queue-badge');
    if (queue.queued > 0) {
      badge.className = 'badge warn';
      badge.textContent = `排队 ${queue.queued} · 执行 ${queue.running}`;
    } else if (queue.running > 0) {
      badge.className = 'badge ok';
      badge.textContent = `执行中 ${queue.running}`;
    } else if (queue.recent_failed > 0) {
      // 队里没有任务了，红色只该用于「现在就有问题」；只统计近 N 小时，
      // 否则累计失败数会让这个提示在问题早已修好之后仍然挂在界面上。
      badge.className = 'badge idle';
      badge.textContent = `队列空闲 · 近${queue.recent_hours}小时失败 ${queue.recent_failed}（累计 ${queue.failed}）`;
    } else {
      badge.className = 'badge idle';
      badge.textContent = '队列空闲';
    }
    S.activeRuns = queue.queued + queue.running;
    const llm = $('#llm-badge');
    if (providers.default) {
      llm.className = 'badge ok';
      llm.textContent = `LLM 默认：${providers.default}`;
    } else if (providers.items.length) {
      llm.className = 'badge warn';
      llm.textContent = `LLM ${providers.items.length} 个，未设默认`;
    } else {
      llm.className = 'badge err';
      llm.textContent = 'LLM 未配置';
    }
    S.providers = providers.items;
  } catch (exc) {
    $('#queue-badge').className = 'badge err';
    $('#queue-badge').textContent = '服务不可用';
    console.error(exc);
  }
}

/** 队列轮询：有任务时快轮，空闲时慢轮，页面隐藏时停轮。 */
async function pollLoop() {
  if (document.hidden) return;
  await refreshBadges();
  if (currentView === 'search') {
    try {
      await loadRuns();
    } catch (exc) {
      console.error(exc);
    }
  }
}
setInterval(pollLoop, 4000);

/* ================= 3. 职位搜索 ================= */

const SITE_NAMES = {};

async function loadSites() {
  const data = await api('/api/sites');
  S.sites = data.sites || [];
  S.sites.forEach((site) => {
    SITE_NAMES[site.id] = site.name;
  });
  renderSitePicker();
  renderSiteStatus();
  const errors = $('#site-errors');
  if (errors) {
    errors.textContent = Object.entries(data.config_errors || {})
      .map(([site, message]) => `${site}: ${message}`)
      .join('\n');
  }
  return data;
}

function renderSitePicker() {
  const box = $('#site-picker');
  box.innerHTML = '';
  const enabled = S.sites.filter((s) => s.enabled);
  if (!enabled.length) {
    box.appendChild(el('span', { class: 'hint', text: '没有启用的站点，请在 config/sites/*.yaml 中打开' }));
    return;
  }
  for (const site of enabled) {
    box.appendChild(
      el('label', { class: 'chip' }, [
        el('input', { type: 'checkbox', value: site.id, checked: true }),
        el('span', { text: site.name }),
      ])
    );
  }
}

function pickedSites() {
  return $$('#site-picker input:checked').map((input) => input.value);
}

async function loadCities() {
  const data = await api('/api/sites/cities');
  S.cities = data.cities || [];
  const fill = (select, blank) => {
    if (!select) return;
    const current = select.value;
    select.innerHTML = '';
    select.appendChild(el('option', { value: '', text: blank }));
    for (const city of S.cities) {
      select.appendChild(el('option', { value: city.name, text: city.job_count ? `${city.name}（库内 ${city.job_count}）` : city.name }));
    }
    select.value = current;
  };
  fill($('select[name="city"]'), '全部');
  fill($('#city-filter'), '全部');
  const siteFilter = $('#site-filter');
  if (siteFilter) {
    siteFilter.innerHTML = '';
    siteFilter.appendChild(el('option', { value: '', text: '全部' }));
    for (const site of S.sites.filter((s) => s.job_count > 0 || s.enabled)) {
      siteFilter.appendChild(el('option', { value: site.id, text: `${site.name}（${site.job_count}）` }));
    }
  }
}

$('#search-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const sites = pickedSites();
  if (!sites.length) {
    toast('请至少勾选一个站点', 'err');
    return;
  }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const data = await api('/api/jobs/search', {
      method: 'POST',
      body: {
        keyword: form.keyword.value.trim(),
        city: form.city.value,
        sites,
        pages: form.pages.value ? Number(form.pages.value) : null,
        detail_limit: form.detail_limit.value ? Number(form.detail_limit.value) : null,
        force: form.force.checked,
      },
    });
    toast(`已加入队列 ${data.count} 个任务（串行执行，先查本地缓存）`);
    form.keyword.value = form.keyword.value.trim();
    await Promise.all([loadRuns(), refreshBadges()]);
  } catch (exc) {
    fail(exc);
  } finally {
    button.disabled = false;
  }
});

$('#runs-refresh').addEventListener('click', () => loadRuns().catch(fail));

const RUN_STATUS = { queued: '排队中', running: '执行中', succeeded: '完成', failed: '失败', skipped: '跳过' };

function runCard(run) {
  const siteName = SITE_NAMES[run.site] || run.site;
  const statusLabel = RUN_STATUS[run.status] || run.status;
  // queued 阶段一律显示「排队中」，不得借用执行阶段的文案
  const stageText = run.status === 'queued' ? '排队中' : run.stage_label || run.stage;
  const meta = [];
  if (run.found) meta.push(`抓到 ${run.found} 条`);
  if (run.stored) meta.push(`新增 ${run.stored} 条`);
  if (run.elapsed_ms) meta.push(`耗时 ${(run.elapsed_ms / 1000).toFixed(1)}s`);
  if (run.cached) meta.push('命中缓存');
  meta.push(fmtAge(run.finished_at || run.started_at || run.created_at));
  return el('div', { class: `run ${run.status}` }, [
    el('div', { class: 'rhead' }, [
      el('span', { text: `${siteName} · ${run.keyword}${run.city ? ' @ ' + run.city : ''}` }),
      el('span', { class: 'grow' }),
      el('span', { class: `stage ${run.status}`, text: `${statusLabel}｜${stageText}` }),
    ]),
    el('div', { class: 'rmeta', text: meta.join(' · ') }),
    run.message ? el('div', { class: 'rmeta', text: run.message }) : null,
    run.status === 'running' ? el('div', { class: 'bar' }, [el('i')]) : null,
    run.status === 'succeeded' || run.status === 'cached'
      ? el('div', { class: 'rmeta' }, [
          el('button', {
            class: 'link',
            type: 'button',
            text: '在职位库中查看这批结果 →',
            onclick: () => {
              const form = $('#filter-form');
              form.include.value = run.keyword || '';
              form.exclude.value = '';
              setSelect(form.cities, run.city);
              setSelect(form.sites, run.site);
              S.offset = 0;
              switchView('jobs');
            },
          }),
        ])
      : null,
  ]);
}

async function loadRuns() {
  const data = await api('/api/jobs/runs?limit=30');
  const box = $('#runs');
  box.innerHTML = '';
  const rows = data.runs || [];
  if (!rows.length) {
    box.appendChild(el('span', { class: 'hint', text: '暂无任务，左侧发起一次搜索即可入队' }));
  }
  for (const run of rows) box.appendChild(runCard(run));
  const worker = data.worker || {};
  if (worker.running && worker.active_run) {
    box.insertBefore(
      el('div', { class: 'hint', text: `抓取进程存活，正在执行任务 #${worker.active_run}` }),
      box.firstChild
    );
  }
}

function siteRow(site) {
  const state = site.state || {};
  const task = site.login_task || {};
  let pill;
  if (task.running) pill = el('span', { class: 'pill warn', text: '登录进行中' });
  else if (state.logged_in === true) pill = el('span', { class: 'pill ok', text: '已登录' });
  else if (state.logged_in === false) pill = el('span', { class: 'pill err', text: '未登录' });
  else pill = el('span', { class: 'pill', text: '未检测' });
  return el('div', { class: 'site-row', 'data-site': site.id }, [
    el('b', { text: site.name }),
    pill,
    el('span', {
      class: 'grow',
      text: task.running
        ? task.message || '正在等待扫码…'
        : `库内 ${site.job_count} 条｜排队 ${site.queue.queued}·执行 ${site.queue.running}｜检测于 ${fmtAge(state.checked_at)}${state.last_error ? '｜' + state.last_error.slice(0, 80) : ''}`,
    }),
    el('button', { type: 'button', text: '登录', onclick: () => startLogin(site.id) }),
    el('button', { type: 'button', text: '检查', onclick: () => checkLogin(site.id) }),
  ]);
}

function renderSiteStatus() {
  const box = $('#site-status');
  if (!box) return;
  box.innerHTML = '';
  if (!S.sites.length) {
    box.appendChild(el('span', { class: 'hint', text: '未加载到站点配置' }));
    return;
  }
  for (const site of S.sites) box.appendChild(siteRow(site));
}

async function checkLogin(siteId) {
  toast('正在用本机 profile 打开站点检查登录态…', 'ok', 2500);
  try {
    const data = await api(`/api/sites/${siteId}/check`, { method: 'POST' });
    toast(data.logged_in ? '登录态有效' : '登录态已失效，请重新扫码', data.logged_in ? 'ok' : 'err');
  } catch (exc) {
    toast(exc.message, 'err', 8000);
  }
  await loadSites().catch(fail);
}

const loginTimers = {};
async function startLogin(siteId) {
  try {
    const data = await api(`/api/sites/${siteId}/login`, { method: 'POST' });
    toast(data.already_running ? '该站点的登录窗口已经在等待扫码' : '已弹出浏览器窗口，请在新窗口完成扫码登录', 'ok', 6000);
    watchLogin(siteId);
  } catch (exc) {
    fail(exc);
  }
}

function watchLogin(siteId) {
  if (loginTimers[siteId]) return;
  loginTimers[siteId] = setInterval(async () => {
    try {
      const status = await api(`/api/sites/${siteId}/login`, { silent: true });
      await loadSites();
      if (!status.running) {
        clearInterval(loginTimers[siteId]);
        delete loginTimers[siteId];
        // 窗口被关掉只是「需要复查」，不是失败，用中性色；真正失败才红色
        const kind = status.stage === 'done' ? 'ok' : status.stage === 'closed' ? 'info' : 'err';
        toast(status.message || '登录流程结束', kind, 8000);
      }
    } catch (exc) {
      clearInterval(loginTimers[siteId]);
      delete loginTimers[siteId];
      console.error(exc);
    }
  }, 2500);
}

LOADERS.search = async () => {
  await Promise.all([loadSites(), loadCities(), loadRuns()]);
  S.sites.filter((s) => s.login_task && s.login_task.running).forEach((s) => watchLogin(s.id));
};

/* ================= 4. 职位库 ================= */

function filterParams() {
  const form = $('#filter-form');
  const multi = (select) => Array.from(select.selectedOptions).map((o) => o.value).filter(Boolean).join(',');
  return {
    include: form.include.value.trim(),
    exclude: form.exclude.value.trim(),
    cities: multi(form.cities),
    sites: multi(form.sites),
    salary_min_k: form.salary_min_k.value,
    salary_max_k: form.salary_max_k.value,
    experience_max_years: form.experience_max_years.value,
    education_max: form.education_max.value,
    within_days: form.within_days.value,
    sort: form.sort.value,
    favorite: form.favorite.checked ? 'true' : '',
    has_jd: form.has_jd.checked ? 'true' : '',
    limit: S.limit,
    offset: S.offset,
  };
}

function salaryMedian(job) {
  if (job.salary_min && job.salary_max) return (job.salary_min + job.salary_max) / 2 / 1000;
  return 0;
}

const JOB_STATUS = { new: '新建', interested: '想看', applied: '已投递', done: '已拿', ignored: '忽略' };

function jobCard(job) {
  const siteName = SITE_NAMES[job.site] || job.site;
  const tags = (job.labels || []).slice(0, 8).map((text) => el('span', { class: 'tag', text: String(text) }));
  const sub = [
    el('span', { text: job.company || '-' }),
    el('span', { text: [job.city, job.district].filter(Boolean).join(' · ') || '城市未知' }),
    job.experience ? el('span', { text: job.experience }) : null,
    job.education ? el('span', { text: job.education }) : null,
    el('span', { class: 'tag site', text: siteName }),
    job.has_detail ? el('span', { class: 'pill ok', text: '有详情' }) : el('span', { class: 'pill', text: '仅列表' }),
    job.match_score ? el('span', { class: 'tag score', text: `匹配 ${job.match_score}` }) : null,
    job.favorite ? el('span', { class: 'tag fav', text: '★ 收藏' }) : null,
    el('span', { class: 'pill', text: JOB_STATUS[job.status] || job.status }),
  ];
  const statusSelect = el(
    'select',
    { class: 'status', title: '标记投递状态' },
    Object.entries(JOB_STATUS).map(([value, text]) => el('option', { value, text, selected: value === job.status }))
  );
  statusSelect.addEventListener('change', async () => {
    try {
      await api(`/api/jobs/${job.id}`, { method: 'PATCH', body: { status: statusSelect.value } });
      toast(`已标记为「${JOB_STATUS[statusSelect.value]}」`);
    } catch (exc) {
      fail(exc);
    }
  });
  return el('div', { class: 'job', 'data-id': job.id }, [
    el('div', { class: 't' }, [
      job.url
        ? el('a', { href: job.url, target: '_blank', rel: 'noreferrer', text: job.title })
        : el('span', { text: job.title }),
    ]),
    el('div', { class: 'salary', text: fmtMoney(job) + (job.salary_period_months > 12 ? ` ·${job.salary_period_months}薪` : '') }),
    el('div', { class: 'sub' }, sub),
    job.brief ? el('div', { class: 'brief', text: job.brief.slice(0, 220) }) : null,
    tags.length ? el('div', { class: 'tags' }, tags) : null,
    el('div', { class: 'acts' }, [
      el('button', { type: 'button', text: '详情', onclick: () => openJob(job.id) }),
      job.has_detail ? null : el('button', { type: 'button', text: '补抓详情', onclick: () => fetchDetail(job.id) }),
      el('button', { type: 'button', text: job.favorite ? '取消收藏' : '收藏', onclick: () => toggleFav(job.id, !job.favorite) }),
      statusSelect,
      el('button', { type: 'button', text: '去改写', onclick: () => gotoWorkbench(job) }),
      el('span', { class: 'grow' }),
      el('span', { class: 'hint', text: `更新于 ${fmtAge(job.updated_at)}` }),
      el('button', { type: 'button', text: '删除', onclick: () => removeJob(job.id, job.title) }),
    ]),
  ]);
}

async function loadJobs() {
  const data = await api('/api/jobs' + query(filterParams()));
  S.jobs = data.items || [];
  S.total = data.total || 0;
  const box = $('#jobs-list');
  box.innerHTML = '';
  if (!S.jobs.length) {
    box.appendChild(
      el('span', {
        class: 'hint',
        text: '没有符合条件的职位。职位库是按你的筛选条件从本地数据库取的——先去「职位搜索」抓一批，或用「只到有 JD」之外的宽松条件。',
      })
    );
  }
  for (const job of S.jobs) box.appendChild(jobCard(job));
  $('#jobs-count').textContent = `命中 ${S.total} 条，本页 ${S.jobs.length} 条`;
  $('#page-info').textContent = `第 ${Math.floor(S.offset / S.limit) + 1} 页 / 共 ${Math.max(1, Math.ceil(S.total / S.limit))} 页`;
  $('#prev-page').disabled = S.offset <= 0;
  $('#next-page').disabled = S.offset + S.limit >= S.total;
}

$('#filter-form').addEventListener('submit', (event) => {
  event.preventDefault();
  S.offset = 0;
  loadJobs().catch(fail);
});
$('#filter-reset').addEventListener('click', () => {
  $('#filter-form').reset();
  S.offset = 0;
  loadJobs().catch(fail);
});
$('#prev-page').addEventListener('click', () => {
  S.offset = Math.max(0, S.offset - S.limit);
  loadJobs().catch(fail);
});
$('#next-page').addEventListener('click', () => {
  S.offset += S.limit;
  loadJobs().catch(fail);
});

async function toggleFav(jobId, value) {
  try {
    await api(`/api/jobs/${jobId}`, { method: 'PATCH', body: { favorite: value } });
    const card = $(`.job[data-id="${jobId}"]`);
    if (card) {
      const job = S.jobs.find((j) => j.id === jobId);
      if (job) job.favorite = value;
      loadJobs().catch(fail);
    }
  } catch (exc) {
    fail(exc);
  }
}

async function fetchDetail(jobId) {
  toast('正在打开详情页补抓 JD…', 'ok', 2500);
  try {
    const job = await api(`/api/jobs/${jobId}/detail`, { method: 'POST' });
    toast(job.has_detail ? '详情已补全' : '详情页没拿到更多文字，可能被风控', job.has_detail ? 'ok' : 'err');
    await loadJobs();
  } catch (exc) {
    toast(exc.message, 'err', 8000);
  }
}

async function removeJob(jobId, title) {
  if (!(await askConfirm('删除职位', `确定删除「${title}」？抓取记录会保留，仅移除这条职位。`))) return;
  try {
    await api(`/api/jobs/${jobId}`, { method: 'DELETE' });
    toast('已删除');
    await loadJobs();
  } catch (exc) {
    fail(exc);
  }
}

async function openJob(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    const wrap = el('div', { class: 'pad' }, [
      el('div', { class: 'kv' }, [
        el('b', { text: '岗位' }), el('span', { text: job.title }),
        el('b', { text: '公司' }), el('span', { text: job.company || '-' }),
        el('b', { text: '城市' }), el('span', { text: [job.city, job.district].filter(Boolean).join(' · ') || '-' }),
        el('b', { text: '薪资' }), el('span', { text: `${fmtMoney(job)}（${job.salary_period_months || 12} 薪）` }),
        el('b', { text: '经验/学历' }), el('span', { text: `${job.experience || '-'} / ${job.education || '-'}` }),
        el('b', { text: '来源' }), el('span', { text: `${job.source} · ${fmtTime(job.created_at)}` }),
        el('b', { text: '链接' }), el('a', { href: job.url || '#', target: '_blank', rel: 'noreferrer', text: job.url || '-' }),
      ]),
      el('div', { class: 'divider' }),
      el('h3', { text: '职位描述' }),
      el('pre', { class: 'pre', text: job.jd_text || job.brief || '（没有 JD 正文，可点「补抓详情」）' }),
    ]);
    if (job.notes !== undefined) {
      const notes = el('textarea', { rows: 3, placeholder: '给这个职位写点备注（投递进度、面试官、内推人）' });
      notes.value = job.notes || '';
      notes.addEventListener('blur', async () => {
        try {
          await api(`/api/jobs/${job.id}`, { method: 'PATCH', body: { notes: notes.value } });
        } catch (exc) {
          console.error(exc);
        }
      });
      wrap.appendChild(el('div', { class: 'divider' }));
      wrap.appendChild(el('h3', { text: '备注' }));
      wrap.appendChild(notes);
    }
    const footer = el('div', { class: 'row' }, [
      el('button', { class: 'primary', type: 'button', text: '用这个职位改写简历', onclick: () => { closeModal(); gotoWorkbench(job); } }),
      job.has_detail ? null : el('button', { type: 'button', text: '补抓详情', onclick: () => fetchDetail(job.id) }),
      el('button', { type: 'button', text: '只拆解 JD', onclick: () => analyzeJob(job.id) }),
    ]);
    wrap.appendChild(footer);
    openModal(job.title, wrap, { text: job.jd_text || job.brief || '' });
  } catch (exc) {
    fail(exc);
  }
}

async function analyzeJob(jobId) {
  try {
    const data = await api(`/api/jobs/${jobId}/analyze`, { method: 'POST' });
    renderRequirements(data.requirements || [], data.summary);
    toast(`拆解出 ${data.requirements.length} 条要求（${data.mode === 'llm' ? 'LLM' : '本地关键词'}）`);
  } catch (exc) {
    toast(exc.message, 'err', 8000);
  }
}

$('#paste-job').addEventListener('click', () => {
  const form = el('form', { class: 'pad' }, [
    el('label', {}, [el('span', { class: 'fhint', text: '岗位名 *' }), el('input', { name: 'title', required: true })]),
    el('label', {}, [el('span', { class: 'fhint', text: '公司' }), el('input', { name: 'company' })]),
    el('label', {}, [el('span', { class: 'fhint', text: '城市' }), el('input', { name: 'city' })]),
    el('label', {}, [el('span', { class: 'fhint', text: '薪资原文（如 25-40k·15薪）' }), el('input', { name: 'salary_text' })]),
    el('label', {}, [el('span', { class: 'fhint', text: '经验要求' }), el('input', { name: 'experience' })]),
    el('label', {}, [el('span', { class: 'fhint', text: '原始链接（可留空）' }), el('input', { name: 'url' })]),
    el('label', {}, [el('span', { class: 'fhint', text: '职位描述全文 *' }), el('textarea', { name: 'jd_text', rows: 14, required: true })]),
    el('div', { class: 'row' }, [
      el('button', { class: 'primary', type: 'submit', text: '入库' }),
      el('span', { class: 'grow' }),
      el('span', { class: 'hint', text: '来源会记成 paste，方便和抓取结果区分' }),
    ]),
  ]);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    try {
      const job = await api('/api/jobs/paste', {
        method: 'POST',
        body: {
          title: form.title.value.trim(),
          company: form.company.value.trim(),
          city: form.city.value.trim(),
          salary_text: form.salary_text.value.trim(),
          experience: form.experience.value.trim(),
          jd_text: form.jd_text.value,
          url: form.url.value.trim(),
        },
      });
      closeModal();
      toast(`已入库：${job.title}`);
      S.offset = 0;
      await loadJobs();
    } catch (exc) {
      toast(exc.message, 'err', 8000);
    }
  });
  openModal('粘贴一个职位', form);
});

LOADERS.jobs = async () => {
  if (!S.sites.length) await loadSites();
  await Promise.all([loadJobs(), loadFacets()]);
};

async function loadFacets() {
  try {
    const data = await api('/api/jobs/facets');
    $('#jobs-count').textContent = `职位库共 ${data.total} 条`;
  } catch (exc) {
    console.error(exc);
  }
}

/* ================= 5. 简历与事实库 ================= */

/* 事实库编辑按这套表结构渲染；后端 Profile 允许额外字段，因此新增字段
   只需在这里加一行，不需要改数据库。 */
const FACT_SECTIONS = [
  { key: 'basic', label: '基本信息', kind: 'basic', fields: [['name', '姓名'], ['phone', '电话'], ['email', '邮箱'], ['city', '城市'], ['years_experience', '工作年限'], ['intent_position', '目标岗位'], ['intent_city', '期望城市'], ['homepage', '主页']] },
  { key: 'summary', label: '个人简介', kind: 'summary', fields: [['text', '简介正文', 'area']] },
  { key: 'skills', label: '技能', kind: 'items', labelField: 'name', fields: [['name', '技能'], ['level', '熟练度'], ['years', '使用年限'], ['evidence', '佐证（做过什么）', 'area']] },
  { key: 'experiences', label: '工作经历', kind: 'bulleted', labelField: 'company', fields: [['company', '公司'], ['title', '职位'], ['start', '开始'], ['end', '结束'], ['city', '城市'], ['description', '职责描述', 'area'], ['tech_stack', '技术栈（逗号分隔）', 'list']], bulletLabel: '成果条目（改写时的主要引用点）' },
  { key: 'projects', label: '项目经历', kind: 'bulleted', labelField: 'name', fields: [['name', '项目'], ['role', '角色'], ['start', '开始'], ['end', '结束'], ['description', '项目说明', 'area'], ['tech_stack', '技术栈（逗号分隔）', 'list']], bulletLabel: '项目成果' },
  { key: 'education', label: '教育背景', kind: 'items', labelField: 'school', fields: [['school', '学校'], ['degree', '学历'], ['major', '专业'], ['start', '开始'], ['end', '结束'], ['notes', '备注']] },
  { key: 'certificates', label: '证书', kind: 'items', labelField: 'name', fields: [['name', '名称'], ['year', '年份'], ['label', '编号/机构'], ['text', '补充说明']] },
  { key: 'awards', label: '奖项', kind: 'items', labelField: 'name', fields: [['name', '名称'], ['year', '年份'], ['label', '颁发方'], ['text', '补充说明']] },
  { key: 'others', label: '其他', kind: 'items', labelField: 'name', fields: [['name', '条目'], ['year', '时间'], ['label', '标签'], ['text', '内容', 'area']] },
];

const LIST_FIELDS = new Set(['tech_stack']);

function getPath(obj, path) {
  return path.split('.').reduce((acc, key) => (acc === null || acc === undefined ? acc : acc[key]), obj);
}

function setPath(obj, path, value) {
  const keys = path.split('.');
  let cursor = obj;
  for (let i = 0; i < keys.length - 1; i += 1) {
    const key = keys[i];
    if (cursor[key] === undefined || cursor[key] === null) cursor[key] = /^\d+$/.test(keys[i + 1]) ? [] : {};
    cursor = cursor[key];
  }
  cursor[keys[keys.length - 1]] = value;
}

function ensureProfile() {
  if (!S.profile || typeof S.profile !== 'object') S.profile = {};
  for (const section of FACT_SECTIONS) {
    if (section.kind === 'items' || section.kind === 'bulleted') {
      if (!Array.isArray(S.profile[section.key])) S.profile[section.key] = [];
    } else if (section.kind === 'basic') {
      if (!S.profile.basic) S.profile.basic = {};
    } else if (!S.profile.summary) {
      S.profile.summary = {};
    }
  }
  return S.profile;
}

function markDirty() {
  S.profileDirty = true;
  const meta = $('#resume-meta');
  if (meta) meta.textContent = '（有未保存的修改）';
}

function fieldRow(section, path, [key, label, hint], value) {
  const full = `${path}.${key}`;
  const listField = hint === 'list' || LIST_FIELDS.has(key);
  const area = hint === 'area';
  const input = el(area || listField ? 'textarea' : 'input', {
    type: area || listField ? null : 'text',
    rows: area ? 2 : null,
    'data-path': full,
    placeholder: label,
  });
  input.value = listField ? (value || []).join('，') : value === undefined || value === null ? '' : String(value);
  input.addEventListener('input', () => {
    setPath(S.profile, full, listField ? input.value.split(/[，,]/).map((s) => s.trim()).filter(Boolean) : input.value);
    markDirty();
  });
  return el('label', {}, [el('span', { class: 'fhint', text: label }), input]);
}

function bulletBlock(sectionKey, itemPath, item, index) {
  if (!Array.isArray(item.bullets)) item.bullets = [];
  const bullet = item.bullets[index];
  const path = `${itemPath}.bullets.${index}`;
  const area = el('textarea', { rows: 2, 'data-path': `${path}.text`, placeholder: '写一条能量化的成果，例如：主导订单服务拆分，P99 从 800ms 降到 210ms' });
  area.value = bullet.text || '';
  area.addEventListener('input', () => {
    setPath(S.profile, `${path}.text`, area.value);
    markDirty();
  });
  const metrics = el('input', { type: 'text', 'data-path': `${path}.metrics`, placeholder: '量化指标（可选，逗号分隔）' });
  metrics.value = (bullet.metrics || []).join('，');
  metrics.addEventListener('input', () => {
    setPath(S.profile, `${path}.metrics`, metrics.value.split(/[，,]/).map((s) => s.trim()).filter(Boolean));
    markDirty();
  });
  return el('div', { class: 'fact' }, [
    el('div', {}, [
      el('span', { class: 'fid', text: bullet.id || `${path}` }),
      el('span', { class: 'grow' }),
      el('button', {
        class: 'link',
        type: 'button',
        text: '删除这条',
        onclick: () => {
          getPath(S.profile, `${itemPath}.bullets`).splice(index, 1);
          markDirty();
          renderFacts();
        },
      }),
    ]),
    area,
    metrics,
  ]);
}

function itemBlock(section, item, index) {
  const path = `${section.key}.${index}`;
  const title = item[section.labelField] || `${section.label} ${index + 1}`;
  const head = el('div', {}, [
    el('span', { class: 'fid', text: item.id || `待分配 #${index + 1}` }),
    el('b', { text: title }),
    el('span', { class: 'grow' }),
    el('button', {
      class: 'link',
      type: 'button',
      text: '删除',
      onclick: () => {
        getPath(S.profile, section.key).splice(index, 1);
        markDirty();
        renderFacts();
      },
    }),
  ]);
  const fields = el('div', { class: 'fields' }, section.fields.map((meta) => fieldRow(section, path, meta, getPath(item, meta[0]))));
  const parts = [head, fields];
  if (section.kind === 'bulleted') {
    // 必须挂在 item 上（而不是本地副本），否则新增/删除的条目不会写回 S.profile
    if (!Array.isArray(item.bullets)) item.bullets = [];
    parts.push(el('div', { class: 'fact-group', text: section.bulletLabel }));
    item.bullets.forEach((_, i) => parts.push(bulletBlock(section.key, path, item, i)));
    parts.push(
      el('button', {
        type: 'button',
        text: '+ 增加一条成果',
        onclick: () => {
          if (!Array.isArray(getPath(S.profile, `${path}.bullets`))) setPath(S.profile, `${path}.bullets`, []);
          getPath(S.profile, `${path}.bullets`).push({ id: '', text: '', metrics: [] });
          markDirty();
          renderFacts();
        },
      })
    );
  }
  return el('div', { class: 'fact' }, parts);
}

function renderFacts() {
  const box = $('#fact-editor');
  box.innerHTML = '';
  if (!S.profile) {
    box.appendChild(el('span', { class: 'hint', text: '先选择一份简历' }));
    $('#resume-meta').textContent = '';
    return;
  }
  ensureProfile();
  const profile = S.profile;
  const basic = profile.basic || {};
  $('#resume-meta').textContent = S.profileDirty
    ? '（有未保存的修改）'
    : `事实条目 ${profile._factCount || 0} 条｜来源 ${profile._source_file || profile._source_type || '-'}`;
  for (const section of FACT_SECTIONS) {
    box.appendChild(el('div', { class: 'fact-group', text: section.label }));
    if (section.kind === 'basic') {
      const fields = el('div', { class: 'fields' }, section.fields.map((meta) => fieldRow(section, 'basic', meta, basic[meta[0]])));
      box.appendChild(el('div', { class: 'fact' }, [fields]));
      continue;
    }
    if (section.kind === 'summary') {
      const summary = profile.summary || {};
      const area = el('textarea', { rows: 3, 'data-path': 'summary.text', placeholder: '三句话讲清你是谁、最硬的经历、想找什么岗位' });
      area.value = summary.text || '';
      area.addEventListener('input', () => {
        setPath(S.profile, 'summary.text', area.value);
        markDirty();
      });
      box.appendChild(el('div', { class: 'fact' }, [el('div', {}, [el('span', { class: 'fid', text: 'summary' })]), area]));
      continue;
    }
    const items = profile[section.key] || [];
    items.forEach((item, index) => box.appendChild(itemBlock(section, item, index)));
    box.appendChild(
      el('button', {
        type: 'button',
        text: `+ 新增${section.label}`,
        onclick: () => {
          if (!Array.isArray(S.profile[section.key])) S.profile[section.key] = [];
          const fresh = { id: '' };
          for (const meta of section.fields) fresh[meta[0]] = meta[2] === 'list' ? [] : '';
          if (section.kind === 'bulleted') fresh.bullets = [];
          S.profile[section.key].push(fresh);
          markDirty();
          renderFacts();
        },
      })
    );
  }
}

async function loadResumes() {
  const data = await api('/api/resumes');
  S.resumes = data.items || [];
  const box = $('#resume-list');
  box.innerHTML = '';
  if (!S.resumes.length) {
    box.appendChild(el('span', { class: 'hint', text: '还没有简历，先上传或粘贴一份' }));
    return;
  }
  if (!S.resumeId || !S.resumes.some((r) => r.id === S.resumeId)) S.resumeId = data.active_id;
  for (const row of S.resumes) {
    box.appendChild(
      el('div', { class: `item${row.id === S.resumeId ? ' active' : ''}`, onclick: () => openResume(row.id) }, [
        el('div', { class: 'grow' }, [
          el('b', { text: row.name }),
          el('span', { text: `${row.fact_count} 条事实 · ${row.source_type === 'upload' ? row.source_file : '手工录入'} · ${fmtAge(row.updated_at)}` }),
        ]),
        row.is_active ? el('span', { class: 'pill ok', text: '当前使用' }) : null,
        row.facts_confirmed ? el('span', { class: 'pill', text: '已确认' }) : el('span', { class: 'pill warn', text: '待确认' }),
        el('button', {
          class: 'link',
          type: 'button',
          text: '删除',
          onclick: async (event) => {
            event.stopPropagation();
            if (!(await askConfirm('删除简历', `删除「${row.name}」会连带删除它的 ${row.rewrite_count ?? 0} 条改写记录，确定？`))) return;
            try {
              await api(`/api/resumes/${row.id}`, { method: 'DELETE' });
              if (S.resumeId === row.id) S.resumeId = null;
              toast('已删除');
              await loadResumes();
            } catch (exc) {
              fail(exc);
            }
          },
        }),
      ])
    );
  }
}

async function openResume(resumeId) {
  try {
    const data = await api(`/api/resumes/${resumeId}`);
    S.resumeId = resumeId;
    S.profile = data.profile || {};
    S.profile._factCount = data.fact_count;
    S.profile._source_file = data.source_file;
    S.profile._source_type = data.source_type;
    S.profileDirty = false;
    renderFacts();
    await loadResumes();
    const gaps = data.needs_confirmation || [];
    if (gaps.length) toast('解析完成，但有几处需要你确认：\n· ' + gaps.join('\n· '), 'warn', 12000);
  } catch (exc) {
    fail(exc);
  }
}

$('#upload-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const input = form.querySelector('input[type="file"]');
  if (!input.files || !input.files[0]) {
    toast('请选择简历文件', 'err');
    return;
  }
  const data = new FormData();
  data.append('file', input.files[0]);
  data.append('name', form.name.value.trim());
  const button = form.querySelector('button');
  button.disabled = true;
  button.textContent = '解析中…';
  try {
    const result = await api('/api/resumes/upload', { method: 'POST', form: data });
    toast(`解析完成，抽取出 ${result.resume.fact_count} 条事实（${result.meta && result.meta.provider ? result.meta.provider : '本地规则'}）`);
    form.reset();
    await loadResumes();
    await openResume(result.resume.id);
  } catch (exc) {
    fail(exc);
  } finally {
    button.disabled = false;
    button.textContent = '上传并解析';
  }
});

$('#text-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const text = form.text.value.trim();
  if (text.length < 20) {
    toast('粘贴的内容太短（不足 20 字），请至少包含一段完整的工作经历', 'err');
    return;
  }
  const button = form.querySelector('button');
  button.disabled = true;
  try {
    const result = await api('/api/resumes/text', { method: 'POST', body: { name: form.name.value.trim(), text } });
    toast(`解析完成，抽取出 ${result.resume.fact_count} 条事实`);
    form.text.value = '';
    await loadResumes();
    await openResume(result.resume.id);
  } catch (exc) {
    fail(exc);
  } finally {
    button.disabled = false;
  }
});

$('#save-profile').addEventListener('click', async () => {
  if (!S.resumeId || !S.profile) {
    toast('先选择一份简历', 'err');
    return;
  }
  const payload = JSON.parse(JSON.stringify(S.profile));
  delete payload._factCount;
  delete payload._source_file;
  delete payload._source_type;
  try {
    const result = await api(`/api/resumes/${S.resumeId}/profile`, { method: 'PATCH', body: { profile: payload, confirmed: true } });
    S.profileDirty = false;
    toast(`已保存并确认（${result.fact_count} 条事实可引用）`);
    await loadResumes();
    renderFacts();
  } catch (exc) {
    fail(exc);
  }
});

$('#reparse').addEventListener('click', async () => {
  if (!S.resumeId) {
    toast('先选择一份简历', 'err');
    return;
  }
  if (S.profileDirty && !(await askConfirm('重新解析', '当前有未保存的修改，重新解析会用 LLM 结果覆盖事实库，继续？'))) return;
  try {
    const result = await api(`/api/resumes/${S.resumeId}/reparse`, { method: 'POST' });
    toast(`重新解析完成（提示词 ${result.prompt_version}），请再次核对`);
    await openResume(result.resume.id);
  } catch (exc) {
    fail(exc);
  }
});

$('#activate').addEventListener('click', async () => {
  if (!S.resumeId) {
    toast('先选择一份简历', 'err');
    return;
  }
  try {
    const result = await api(`/api/resumes/${S.resumeId}/activate`, { method: 'POST' });
    toast(`「${result.name}」已设为当前简历，改写工作台默认使用它`);
    await loadResumes();
    await loadWorkbenchResumes();
  } catch (exc) {
    fail(exc);
  }
});

LOADERS.resume = async () => {
  await loadResumes();
  if (S.resumeId) await openResume(S.resumeId);
  else renderFacts();
};

/* ================= 6. 改写工作台 ================= */

const REQUIREMENT_KIND = { skill: '技能', experience: '经验', education: '学历', tool: '工具', soft: '软性', other: '其他' };

function renderRequirements(requirements, summaryText) {
  const box = $('#wb-requirements');
  box.innerHTML = '';
  if (summaryText) box.appendChild(el('p', { class: 'hint', text: summaryText }));
  if (!requirements.length) {
    box.appendChild(el('span', { class: 'hint', text: '填好 JD 后点「只拆解 JD」，或直接开始改写（改写会自动拆解）' }));
    return;
  }
  for (const item of requirements) {
    box.appendChild(
      el('div', { class: 'req' }, [
        el('span', { class: 'tag', text: (REQUIREMENT_KIND[item.kind] || item.kind || '要求') + '·' + (item.priority === 'high' ? '硬门槛' : '加分') }),
        el('b', { text: item.label || '' }),
        el('span', { text: item.raw || item.evidence || '' }),
        item.hit ? el('span', { class: 'pill ok', text: `命中 ${item.hit}` }) : el('span', { class: 'pill err', text: '未命中' }),
      ])
    );
  }
}

async function loadWorkbenchJobs() {
  const data = await api('/api/jobs' + query({ has_jd: 'true', limit: 500, sort: 'salary' }));
  const select = $('#wb-job');
  const current = select.value;
  select.innerHTML = '';
  select.appendChild(el('option', { value: '', text: '— 手工粘贴 JD —' }));
  for (const job of data.items) {
    const siteName = SITE_NAMES[job.site] || job.site;
    select.appendChild(
      el('option', {
        value: job.id,
        text: `${job.title}｜${job.company}｜${job.city}｜${fmtMoney(job)}｜${siteName}${job.favorite ? ' ★' : ''}`,
      })
    );
  }
  select.value = current;
}

async function loadWorkbenchResumes() {
  const select = $('#wb-resume');
  if (!select) return;
  try {
    const data = await api('/api/resumes');
    const current = select.value;
    select.innerHTML = '';
    if (!data.items.length) {
      select.appendChild(el('option', { value: '', text: '— 还没有简历，请先到「简历」页上传 —' }));
      return;
    }
    for (const row of data.items) {
      select.appendChild(
        el('option', {
          value: row.id,
          text: `${row.name}（${row.fact_count} 条事实${row.is_active ? ' · 当前' : ''}${row.facts_confirmed ? '' : ' · 待确认'}）`,
        })
      );
    }
    select.value = current || String(data.active_id || '');
  } catch (exc) {
    console.error(exc);
  }
}

$('#wb-job').addEventListener('change', async (event) => {
  const box = $('#wb-job-info');
  const jobId = Number(event.target.value);
  if (!jobId) {
    box.innerHTML = '';
    return;
  }
  try {
    const job = await api(`/api/jobs/${jobId}`);
    const form = $('#wb-form');
    form.title.value = job.title || '';
    form.company.value = job.company || '';
    form.jd_text.value = job.jd_text || job.brief || '';
    box.innerHTML = '';
    const pairs = [
      ['岗位', job.title], ['公司', job.company], ['城市', [job.city, job.district].filter(Boolean).join(' · ')],
      ['薪资', fmtMoney(job)], ['经验/学历', `${job.experience || '-'} / ${job.education || '-'}`],
      ['JD 字数', `${(job.jd_text || '').length} 字`],
      ['简历匹配（本地）', job.local_match ? `${job.local_match.score} 分` : '未计算'],
    ];
    for (const [key, value] of pairs) {
      box.appendChild(el('b', { text: key }));
      box.appendChild(el('span', { text: String(value) }));
    }
    if (job.match) renderRequirements(job.match.requirements || [], job.match.summary);
    if (!(job.jd_text || '').length) toast('这条职位没有 JD 正文，建议先「补抓详情」', 'warn', 6000);
  } catch (exc) {
    fail(exc);
  }
});

$('#wb-analyze').addEventListener('click', async () => {
  const form = $('#wb-form');
  const text = form.jd_text.value.trim();
  if (text.length < 10) {
    toast('先填写或带出职位描述', 'err');
    return;
  }
  const button = form.querySelector('#wb-analyze');
  button.disabled = true;
  button.textContent = '拆解中…';
  try {
    const data = await api('/api/jobs/analyze-text', {
      method: 'POST',
      body: {
        jd_text: text,
        title: form.title.value.trim(),
        company: form.company.value.trim(),
        resume_id: form.resume_id.value ? Number(form.resume_id.value) : null,
      },
    });
    renderRequirements(data.requirements || [], data.summary);
    toast(`拆出 ${data.requirements.length} 条要求，命中 ${data.match ? data.match.hits.length : 0} 条（${data.mode === 'llm' ? 'LLM' : '本地关键词兜底'}）`);
  } catch (exc) {
    fail(exc);
  } finally {
    button.disabled = false;
    button.textContent = '只拆解 JD';
  }
});

$('#wb-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const jobId = Number($('#wb-job').value) || null;
  const jdText = form.jd_text.value.trim();
  if (!jobId && jdText.length < 20) {
    toast('请选择职位，或粘贴一段完整 JD', 'err');
    return;
  }
  if (!form.resume_id.value) {
    toast('请先到「简历」页上传并确认一份简历', 'err', 7000);
    return;
  }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  button.textContent = '改写中…（含溯源校验）';
  $('#rw-meta').textContent = '正在生成，请稍候…';
  try {
    const created = await api('/api/rewrites', {
      method: 'POST',
      body: {
        resume_id: Number(form.resume_id.value),
        job_id: jobId,
        jd_text: jobId ? '' : jdText,
        title: form.title.value.trim(),
        company: form.company.value.trim(),
        length: form.length.value,
        language: form.language.value,
        emphasis: form.emphasis.value.trim(),
        deep_check: form.deep_check.checked,
      },
    });
    await showRewrite(created.id);
    const blocked = (created.audit && created.audit.blocked) || [];
    toast(
      `改写完成：${created.job_title || '未命名岗位'}｜拦截 ${blocked.length} 条无据内容｜引用 ${created.summary.used_refs} 条事实`,
      blocked.length ? 'warn' : 'ok',
      9000
    );
    await loadHistory();
  } catch (exc) {
    fail(exc);
    $('#rw-meta').textContent = '';
  } finally {
    button.disabled = false;
    button.textContent = '开始改写';
  }
});

function renderAudit(data) {
  const box = $('#rw-audit');
  const audit = data.audit || {};
  const blocked = audit.blocked || [];
  const warnings = audit.warnings || [];
  const gaps = audit.gaps || [];
  box.innerHTML = '';
  box.appendChild(
    el('div', { class: 'audit-block' }, [
      el('h4', { text: '概览' }),
      el('div', { class: 'kv' }, [
        el('b', { text: '事实覆盖率' }), el('span', { text: `${audit.coverage ?? 0}%（${(audit.used_refs || []).length}/${audit.facts_total ?? 0} 条被引用）` }),
        el('b', { text: '校验条目' }), el('span', { text: String(audit.checked ?? 0) }),
        el('b', { text: '生成方式' }), el('span', { text: `${data.provider || '-'} · ${data.model || ''}｜提示词 ${data.prompt_version || '-'}` }),
        el('b', { text: 'LLM 调用' }), el('span', { text: `${audit.llm ? audit.llm.calls ?? 0 : 0} 次，兜底 ${audit.llm ? audit.llm.fallbacks ?? 0 : 0} 次` }),
        el('b', { text: 'Markdown' }), el('span', { text: `${data.markdown_length || 0} 字` }),
      ]),
    ])
  );
  box.appendChild(
    el('div', { class: `audit-block ${blocked.length ? 'bad' : 'ok'}` }, [
      el('h4', { text: `拦截（${blocked.length}）—— 模型想写但没有事实支撑` }),
      blocked.length
        ? el('ul', { class: 'audit-list' }, blocked.map((item) =>
            el('li', {}, [el('b', { text: item.where || '' }), el('span', { text: `${item.text || ''} —— ${item.reason || ''}` })])
          ))
        : el('p', { class: 'hint', text: '没有内容被拦截，说明模型严格在事实范围内写作。' }),
    ])
  );
  if (warnings.length) {
    box.appendChild(
      el('div', { class: 'audit-block warn' }, [
        el('h4', { text: `需人工确认（${warnings.length}）` }),
        el('ul', { class: 'audit-list' }, warnings.map((item) =>
          el('li', {}, [el('b', { text: item.where || '' }), el('span', { text: `${item.text || ''} —— ${item.reason || ''}` })])
        )),
      ])
    );
  }
  if (gaps.length) {
    box.appendChild(
      el('div', { class: 'audit-block warn' }, [
        el('h4', { text: `能力缺口（${gaps.length}）—— 建议补充事实或回避` }),
        el('ul', { class: 'audit-list' }, gaps.map((item) => (typeof item === 'string' ? el('li', {}, [el('span', { text: item })]) : el('li', {}, [el('b', { text: item.label || item.requirement || '' }), el('span', { text: item.reason || item.advice || '事实库中没有对应经历，改写时已回避' })])))),
      ])
    );
  }
  if (audit.analysis_error) {
    box.appendChild(el('div', { class: 'audit-block bad' }, [el('h4', { text: 'JD 拆解告警' }), el('p', { text: audit.analysis_error })]));
  }
  if (audit.review_error) {
    box.appendChild(el('div', { class: 'audit-block bad' }, [el('h4', { text: '复核告警' }), el('p', { text: audit.review_error })]));
  }
  const refs = audit.used_refs || [];
  if (refs.length) {
    box.appendChild(
      el('div', { class: 'audit-block' }, [
        el('h4', { text: '被引用的事实 id' }),
        el('div', { class: 'tags' }, refs.map((id) => el('span', { class: 'fid', text: id }))),
      ])
    );
  }
  const raw = el('details', {}, [
    el('summary', { text: '查看结构化改写 JSON（含 fact_refs）' }),
    el('pre', { class: 'pre', text: JSON.stringify(data.result || {}, null, 2) }),
  ]);
  box.appendChild(raw);
}

async function showRewrite(rewriteId) {
  const data = await api(`/api/rewrites/${rewriteId}`);
  S.rewriteId = rewriteId;
  renderAudit(data);
  const meta = [data.job_title || '未命名岗位', `${data.markdown_length || 0} 字`, fmtTime(data.created_at)];
  if (data.message) meta.push(data.message);
  $('#rw-meta').textContent = meta.join('｜');
  const preview = await api(`/api/rewrites/${rewriteId}/preview${query({ deliverable: $('#exp-deliverable').checked ? 'true' : 'false' })}`);
  const box = $('#rw-preview');
  box.innerHTML = '';
  const frame = el('iframe', { class: 'preview-frame', sandbox: 'allow-same-origin', title: '简历预览' });
  frame.srcdoc = preview.html;
  box.appendChild(frame);
  const link = $('#exp-open');
  link.hidden = false;
  link.href = `/api/rewrites/${rewriteId}/raw.html${query({ deliverable: $('#exp-deliverable').checked ? 'true' : 'false' })}`;
  $('#exp-docx').disabled = $('#exp-pdf').disabled = $('#exp-md').disabled = $('#exp-html').disabled = false;
  await loadHistory();
  return data;
}

const RW_STATUS = { succeeded: '通过', empty: '无产出', failed: '失败' };

async function loadHistory() {
  const data = await api('/api/rewrites?limit=40');
  const box = $('#rw-history');
  box.innerHTML = '';
  if (!data.items.length) {
    box.appendChild(el('span', { class: 'hint', text: '尚无改写记录' }));
    return;
  }
  for (const row of data.items) {
    box.appendChild(
      el('div', { class: `item${row.id === S.rewriteId ? ' active' : ''}`, onclick: () => showRewrite(row.id).catch(fail) }, [
        el('div', { class: 'grow' }, [
          el('b', { text: row.job_title || '未命名岗位' }),
          el('span', {
            text: `${fmtTime(row.created_at, false)} · ${row.provider || '-'} · 拦截 ${row.summary.blocked} / 待确认 ${row.summary.warnings} / 覆盖率 ${row.summary.coverage}%`,
          }),
        ]),
        el('span', { class: `pill ${row.status === 'succeeded' ? 'ok' : 'err'}`, text: RW_STATUS[row.status] || row.status }),
        el('button', {
          class: 'link',
          type: 'button',
          text: '删除',
          onclick: async (event) => {
            event.stopPropagation();
            if (!(await askConfirm('删除改写', '删除这条改写记录及其导出文件？'))) return;
            try {
              await api(`/api/rewrites/${row.id}`, { method: 'DELETE' });
              if (S.rewriteId === row.id) S.rewriteId = null;
              toast('已删除');
              await loadHistory();
            } catch (exc) {
              fail(exc);
            }
          },
        }),
      ])
    );
  }
}

$('#exp-deliverable').addEventListener('change', () => {
  if (S.rewriteId) showRewrite(S.rewriteId).catch(fail);
});

const FORMATS = { docx: 'docx', pdf: 'pdf', md: 'markdown', html: 'html' };
for (const [id, format] of Object.entries(FORMATS)) {
  $(`#exp-${id}`).addEventListener('click', async () => {
    if (!S.rewriteId) {
      toast('先生成一次改写', 'err');
      return;
    }
    const button = $(`#exp-${id}`);
    button.disabled = true;
    try {
      const data = await api(`/api/rewrites/${S.rewriteId}/export`, {
        method: 'POST',
        body: { format, deliverable: $('#exp-deliverable').checked },
      });
      toast(`${data.file} 已生成（${(data.size / 1024).toFixed(1)} KB），开始下载`);
      const a = el('a', { href: data.download, download: data.file });
      document.body.appendChild(a);
      a.click();
      a.remove();
    } catch (exc) {
      fail(exc);
    } finally {
      button.disabled = false;
    }
  });
}

function gotoWorkbench(job) {
  switchView('workbench');
  const select = $('#wb-job');
  const wanted = String(job.id);
  if (!Array.from(select.options).some((o) => o.value === wanted)) {
    select.appendChild(el('option', { value: wanted, text: `${job.title}｜${job.company}（刚选中的职位）` }));
  }
  select.value = wanted;
  select.dispatchEvent(new Event('change'));
}

LOADERS.workbench = async () => {
  await Promise.all([loadWorkbenchJobs(), loadWorkbenchResumes(), loadHistory()]);
  $('#wb-job').dispatchEvent(new Event('change'));
  if (!S.rewriteId) renderRequirements([], '');
};

/* ================= 7. 设置 ================= */

/* ---- LLM providers ---- */

function providerPayload(form) {
  const body = {
    name: form.name.value.trim(),
    kind: form.kind.value,
    base_url: form.base_url.value.trim(),
    model: form.model.value.trim(),
    api_key_env: form.api_key_env.value.trim(),
    enabled: form.enabled.checked,
    is_default: form.is_default.checked,
    is_fallback: form.is_fallback.checked,
  };
  if (form.api_key.value.trim()) body.api_key = form.api_key.value.trim();
  if (form.temperature.value) body.temperature = Number(form.temperature.value);
  if (form.max_tokens.value) body.max_tokens = Number(form.max_tokens.value);
  if (form.timeout_s.value) body.timeout_s = Number(form.timeout_s.value);
  return body;
}

async function loadProviders() {
  const data = await api('/api/llm/providers');
  S.providers = data.items;
  const box = $('#provider-list');
  box.innerHTML = '';
  if (!data.items.length) {
    box.appendChild(el('span', { class: 'hint', text: '还没有模型服务。至少添加一个（如 DeepSeek / OpenAI 兼容 / 本地 Ollama），否则简历解析与改写只能走本地兜底。' }));
    return;
  }
  for (const row of data.items) {
    box.appendChild(
      el('div', { class: 'item' }, [
        el('div', { class: 'grow' }, [
          el('b', { text: row.name }),
          el('span', { text: `${row.model}｜${row.kind}｜${row.base_url || '默认端点'}｜密钥：${row.api_key_set ? row.api_key_masked || '已设置' : row.api_key_env || '未设置'}` }),
        ]),
        row.is_default ? el('span', { class: 'pill ok', text: '默认' }) : null,
        row.is_fallback && !row.is_default ? el('span', { class: 'pill', text: '可兜底' }) : null,
        row.enabled ? null : el('span', { class: 'pill err', text: '已停用' }),
        row.last_test_ok ? el('span', { class: 'pill ok', text: `测试通过 ${row.last_test_ms}ms` }) : row.last_test_at ? el('span', { class: 'pill err', text: '上次测试失败' }) : null,
        el('button', {
          type: 'button',
          text: '测试',
          onclick: async (event) => {
            event.stopPropagation();
            const btn = event.target;
            btn.disabled = true;
            btn.textContent = '测试中…';
            try {
              const result = await api(`/api/llm/providers/${row.id}/test`, { method: 'POST' });
              toast(`连通正常（${result.elapsed_ms}ms）：${result.reply}`);
            } catch (exc) {
              toast(exc.message, 'err', 9000);
            } finally {
              await loadProviders();
            }
          },
        }),
        el('button', {
          type: 'button',
          text: '设为默认',
          onclick: async (event) => {
            event.stopPropagation();
            try {
              await api(`/api/llm/providers/${row.id}/default`, { method: 'POST' });
              toast(`「${row.name}」已设为默认`);
              await Promise.all([loadProviders(), refreshBadges()]);
            } catch (exc) {
              fail(exc);
            }
          },
        }),
        el('button', { type: 'button', text: '编辑', onclick: () => editProvider(row) }),
        el('button', {
          class: 'link',
          type: 'button',
          text: '删除',
          onclick: async (event) => {
            event.stopPropagation();
            if (!(await askConfirm('删除模型服务', `删除「${row.name}」？改写历史里记录的 provider 名称会保留。`))) return;
            try {
              await api(`/api/llm/providers/${row.id}`, { method: 'DELETE' });
              toast('已删除');
              await Promise.all([loadProviders(), refreshBadges()]);
            } catch (exc) {
              fail(exc);
            }
          },
        }),
      ])
    );
  }
}

function editProvider(row) {
  S.editProvider = row.id;
  const form = $('#provider-form');
  form.name.value = row.name;
  form.kind.value = row.kind;
  form.base_url.value = row.base_url || '';
  form.model.value = row.model || '';
  form.api_key.value = '';
  form.api_key_env.value = row.api_key_env || '';
  form.temperature.value = row.temperature ?? '';
  form.max_tokens.value = row.max_tokens ?? '';
  form.timeout_s.value = row.timeout_s ?? '';
  form.enabled.checked = !!row.enabled;
  form.is_default.checked = !!row.is_default;
  form.is_fallback.checked = !!row.is_fallback;
  $('#provider-form .span button[type="submit"]').textContent = '保存修改';
  form.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

$('#provider-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const body = providerPayload(form);
  try {
    if (S.editProvider) await api(`/api/llm/providers/${S.editProvider}`, { method: 'PATCH', body });
    else await api('/api/llm/providers', { method: 'POST', body });
    toast(S.editProvider ? '已更新模型服务' : '已添加模型服务');
    form.reset();
    form.enabled.checked = true;
    S.editProvider = 0;
    $('#provider-form .span button[type="submit"]').textContent = '保存';
    await Promise.all([loadProviders(), refreshBadges(), loadChain()]);
  } catch (exc) {
    fail(exc);
  }
});

$('#provider-clear').addEventListener('click', () => {
  const form = $('#provider-form');
  form.reset();
  form.enabled.checked = true;
  S.editProvider = 0;
  $('#provider-form .span button[type="submit"]').textContent = '保存';
});

async function loadChain() {
  try {
    const chain = await api('/api/llm/chain');
    $('#llm-test-out').textContent = chain.chain
      ? `调用链：${chain.chain.map((c) => `${c.name}(${c.model})`).join(' → ')}`
      : '调用链为空，请先添加 provider';
  } catch (exc) {
    console.error(exc);
  }
}

$('#llm-test-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const out = $('#llm-test-out');
  out.textContent = '请求中…';
  try {
    const data = await api('/api/llm/test', {
      method: 'POST',
      body: {
        system: form.system.value,
        user: form.user.value,
        json_mode: form.json_mode.checked,
        temperature: null,
        max_tokens: null,
      },
    });
    out.textContent = `${data.provider} · ${data.elapsed_ms}ms\n\n${data.reply}`;
    toast('试跑成功');
  } catch (exc) {
    out.textContent = `失败：${exc.message}`;
    toast(exc.message, 'err', 9000);
  }
});

/* ---- 站点表 ---- */

function renderSitesTable() {
  const box = $('#sites-table');
  box.innerHTML = '';
  const head = el('tr', {}, ['站点', '状态', '登录态', '库内职位', '队列', '最近错误', '操作'].map((text) => el('th', { text })));
  const table = el('table', {}, [el('thead', {}, [head]), el('tbody')]);
  for (const site of S.sites) {
    const state = site.state || {};
    const task = site.login_task || {};
    const status = site.enabled ? el('span', { class: 'pill ok', text: '启用' }) : el('span', { class: 'pill', text: '已关闭' });
    const login = task.running
      ? el('span', { class: 'pill warn', text: '登录中' })
      : state.logged_in === true
        ? el('span', { class: 'pill ok', text: '已登录' })
        : state.logged_in === false
          ? el('span', { class: 'pill err', text: '未登录' })
          : el('span', { class: 'pill', text: '未检测' });
    table.tBodies[0].appendChild(
      el('tr', {}, [
        el('td', {}, [el('b', { text: site.name }), el('div', { class: 'hint', text: `${site.id}｜${site.homepage}｜${Object.keys(site.cities || {}).length} 个城市别名` })]),
        el('td', {}, [status]),
        el('td', {}, [login, el('div', { class: 'hint', text: `检测于 ${fmtAge(state.checked_at)}` })]),
        el('td', { text: String(site.job_count) }),
        el('td', { text: `排队 ${site.queue.queued} / 执行 ${site.queue.running}` }),
        el('td', {}, [el('span', { class: site.state && site.state.last_error ? 'err-text' : 'hint', text: (state.last_error || '无').slice(0, 120) })]),
        el('td', {}, [
          el('button', { type: 'button', text: '登录', onclick: () => startLogin(site.id) }),
          el('button', { type: 'button', text: '检查', onclick: () => checkLogin(site.id) }),
          el('button', { type: 'button', text: 'YAML', onclick: () => showSiteYaml(site.id) }),
        ]),
      ])
    );
  }
  box.appendChild(table);
}

async function showSiteYaml(siteId) {
  try {
    const data = await api(`/api/sites/${siteId}/config`);
    const wrap = el('div', { class: 'pad' }, [
      el('p', { class: 'hint', text: `路径：${data.path}${data.exists ? '' : '（文件不存在，可新建）'}` }),
      el('pre', { class: 'pre', text: data.yaml }),
    ]);
    openModal(`${SITE_NAMES[siteId] || siteId} 抓取配置`, wrap, { text: data.yaml });
  } catch (exc) {
    fail(exc);
  }
}

$('#sites-refresh')?.addEventListener('click', async () => {
  await loadSites();
  renderSitesTable();
  toast('已刷新站点状态');
});
$('#sites-reload')?.addEventListener('click', async () => {
  try {
    const data = await api('/api/sites/reload', { method: 'POST' });
    await loadSites();
    renderSitesTable();
    toast(`配置已重载：${data.sites.length} 个站点（${data.loaded ? '读到了新的 YAML' : '使用内置默认'}）`);
  } catch (exc) {
    fail(exc);
  }
});

/* ---- 运行参数 ---- */

async function loadTuning() {
  const data = await api('/api/system/settings');
  const form = $('#tuning-form');
  form.innerHTML = '';
  const groups = {};
  for (const [dotted, meta] of Object.entries(data.tunable)) {
    const [group, key] = dotted.split('.');
    (groups[group] ||= []).push([group, key, meta]);
  }
  const GROUP_NAMES = { scraping: '抓取', rewrite: '改写', resume: '简历', llm: 'LLM', server: '服务' };
  for (const [group, items] of Object.entries(groups)) {
    form.appendChild(el('div', { class: 'fact-group', text: GROUP_NAMES[group] || group }));
    const grid = el('div', { class: 'form-grid' });
    for (const [groupName, key, meta] of items) {
      const value = (data.config[groupName] || {})[key];
      const bool = typeof value === 'boolean';
      const input = bool
        ? el('input', { type: 'checkbox', 'data-group': groupName, 'data-key': key })
        : el('input', { type: 'number', step: 'any', min: meta.min ?? '', max: meta.max ?? '', 'data-group': groupName, 'data-key': key });
      if (bool) input.checked = !!value;
      else input.value = value ?? '';
      const overridden = String(data.overrides?.[groupName]?.[key] ?? '') === String(value ?? '');
      const row = el('label', {}, [
        el('span', { class: 'fhint', text: meta.label || key }),
        input,
        el('span', { class: 'hint', text: `${meta.help || ''}${meta.min !== null && meta.max !== null ? `（可填 ${meta.min}~${meta.max}）` : ''}` }),
      ]);
      if (data.overrides && data.overrides[groupName] && key in data.overrides[groupName]) {
        row.querySelector('.fhint').appendChild(el('span', { class: 'tag site', text: '已覆盖' }));
      } else if (overridden) {
        row.querySelector('.fhint').appendChild(el('span', { class: 'tag', text: 'YAML 默认' }));
      }
      grid.appendChild(row);
    }
    form.appendChild(grid);
  }
  form.appendChild(el('p', { class: 'hint', text: `YAML 位置：${data.settings_file || '（未找到 config/settings.yaml）'}` }));
}

$('#tuning-save')?.addEventListener('click', async () => {
  const payload = {};
  for (const input of $$('#tuning-form input[data-group]')) {
    const group = input.dataset.group;
    const key = input.dataset.key;
    const value = input.type === 'checkbox' ? input.checked : input.value === '' ? null : Number(input.value);
    (payload[group] ||= {})[key] = value;
  }
  try {
    await api('/api/system/settings', { method: 'PATCH', body: payload });
    toast('运行参数已保存并生效');
    await loadTuning();
  } catch (exc) {
    toast(exc.message, 'err', 9000);
  }
});

$('#tuning-reset')?.addEventListener('click', async () => {
  if (!(await askConfirm('清除覆盖', '会把运行参数恢复成 config/settings.yaml 里的值。确定？'))) return;
  try {
    await api('/api/system/settings/reset', { method: 'POST' });
    toast('已清除覆盖');
    await loadTuning();
  } catch (exc) {
    fail(exc);
  }
});

/* ---- 提示词 ---- */

async function loadPrompts() {
  const data = await api('/api/prompts');
  const box = $('#prompt-list');
  box.innerHTML = '';
  if (data.not_seeded && data.not_seeded.length) {
    box.appendChild(el('p', { class: 'hint', text: `提示词尚未初始化（${data.not_seeded.join('、')}），先点一次「开始改写」或在数据库里 seed 即可。` }));
  }
  for (const row of data.items) {
    box.appendChild(
      el('div', { class: `item${row.key === S.editPrompt ? ' active' : ''}`, onclick: () => openPrompt(row.key) }, [
        el('div', { class: 'grow' }, [
          el('b', { text: row.label || row.key }),
          el('span', { text: row.description || row.key }),
        ]),
        el('span', { class: 'pill', text: row.version }),
        row.is_default ? el('span', { class: 'pill ok', text: '内置默认' }) : el('span', { class: 'tag site', text: '已自定义' }),
      ])
    );
  }
}

async function openPrompt(key) {
  try {
    const data = await api(`/api/prompts/${key}`);
    S.editPrompt = key;
    const form = $('#prompt-form');
    form.hidden = false;
    $('#prompt-title').textContent = `${data.label || key}（${data.version}）`;
    $('#prompt-desc').textContent = data.description || '';
    form.system.value = data.system;
    form.user.value = data.user;
    await loadPrompts();
  } catch (exc) {
    fail(exc);
  }
}

$('#prompt-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!S.editPrompt) return;
  const form = event.target;
  try {
    const data = await api(`/api/prompts/${S.editPrompt}`, {
      method: 'PUT',
      body: { system: form.system.value, user: form.user.value },
    });
    toast(`已保存，版本号 ${data.version}`);
    await loadPrompts();
    await openPrompt(S.editPrompt);
  } catch (exc) {
    fail(exc);
  }
});

$('#prompt-cancel').addEventListener('click', () => {
  $('#prompt-form').hidden = true;
  S.editPrompt = '';
  loadPrompts().catch(fail);
});

$('#prompt-reset').addEventListener('click', async () => {
  if (!S.editPrompt) return;
  if (!(await askConfirm('恢复默认', '会用代码内置的模板覆盖当前编辑框内容，保存后才写入数据库。继续？'))) return;
  try {
    const data = await api(`/api/prompts/${S.editPrompt}/reset`, { method: 'POST' });
    const form = $('#prompt-form');
    form.system.value = (data.default && data.default.system) || '';
    form.user.value = (data.default && data.default.user) || '';
    toast('已填入内置默认，点「保存」生效');
  } catch (exc) {
    fail(exc);
  }
});

/* ---- API 日志 ---- */

async function loadLogs() {
  const params = { limit: 120, path: $('#log-path').value.trim(), errors_only: $('#log-errors').checked };
  const data = await api('/api/system/logs' + query(params));
  $('#log-stats').textContent = `共 ${data.total} 条，失败 ${data.failed} 条`;
  const box = $('#log-table');
  box.innerHTML = '';
  const head = el('tr', {}, ['时间', '方法', '路径', '状态', '耗时', '错误', '入参'].map((text) => el('th', { text })));
  const table = el('table', {}, [el('thead', {}, [head]), el('tbody')]);
  for (const row of data.items) {
    table.tBodies[0].appendChild(
      el('tr', { class: row.status >= 400 ? 'bad' : '' }, [
        el('td', { text: fmtTime(row.created_at) }),
        el('td', { text: row.method }),
        el('td', { text: row.path }),
        el('td', {}, [el('span', { class: `pill ${row.status >= 400 ? 'err' : row.status >= 200 && row.status < 300 ? 'ok' : ''}`, text: String(row.status) })]),
        el('td', { text: `${row.duration_ms}ms` }),
        el('td', {}, [el('span', { class: 'err-text', text: row.error || '' })]),
        el('td', { title: row.body || '' }, [
          el('span', { text: (row.body || row.query || '').slice(0, 60) || (row.body_bytes ? `${row.body_bytes}B` : '') }),
        ]),
      ])
    );
  }
  box.appendChild(table);
  if (!data.items.length) box.appendChild(el('p', { class: 'hint', text: '没有符合条件的日志' }));
}

$('#log-refresh')?.addEventListener('click', () => loadLogs().catch(fail));
$('#log-errors')?.addEventListener('change', () => loadLogs().catch(fail));
$('#log-path')?.addEventListener('input', debounce(() => loadLogs().catch(fail), 500));
$('#log-clear')?.addEventListener('click', async () => {
  if (!(await askConfirm('清空日志', '删除全部 API 调用日志？（抓取诊断文件不会被删除）'))) return;
  try {
    const data = await api('/api/system/logs', { method: 'DELETE' });
    toast(`已删除 ${data.deleted} 条日志`);
    await loadLogs();
  } catch (exc) {
    fail(exc);
  }
});

/* ---- tab 切换 ---- */

const TAB_LOADERS = { llm: loadProviders, sites: renderSitesTable, tuning: loadTuning, prompts: loadPrompts, logs: loadLogs };

$('#settings-tabs').addEventListener('click', async (event) => {
  const btn = event.target.closest('button[data-tab]');
  if (!btn) return;
  const tab = btn.dataset.tab;
  $$('#settings-tabs button').forEach((b) => b.classList.toggle('active', b === btn));
  $$('.tab').forEach((section) => {
    section.hidden = section.dataset.tab !== tab;
  });
  const loader = TAB_LOADERS[tab];
  if (loader) {
    try {
      await loader();
    } catch (exc) {
      fail(exc);
    }
  }
});

LOADERS.settings = async () => {
  const active = ($('#settings-tabs button.active') || {}).dataset;
  const loader = TAB_LOADERS[active ? active.tab : 'llm'];
  if (loader) await loader();
};

/* ================= 启动 ================= */

async function init() {
  // 探活只用来显示版本号，失败不能让界面停在空白状态——后面的接口调用会各自报错
  try {
    const health = await api('/healthz', { silent: true });
    $('#app-version').textContent = `v${health.version}`;
  } catch (exc) {
    console.warn('健康检查未通过', exc);
  }
  await switchView('search');
  refreshBadges().catch(() => {});
}

document.addEventListener('keydown', (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    if (currentView === 'search') $('#search-form').requestSubmit();
    else if (currentView === 'workbench') $('#wb-form').requestSubmit();
    else if (currentView === 'jobs') $('#filter-form').requestSubmit();
  }
  if (event.key === 'Escape' && !modalBox.hidden) closeModal();
});

init().catch((exc) => {
  console.error(exc);
  toast(`初始化失败：${exc.message}`, 'err', 10000);
});
