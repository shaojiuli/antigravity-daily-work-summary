import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Response, SidecarApp } from 'sidecar_sdk';

const PANEL_DIR = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = dirname(dirname(PANEL_DIR));
const CONFIG_PATH = join(PLUGIN_ROOT, 'config.json');
const STATE_PATH = join(PLUGIN_ROOT, 'state.json');
const META_CACHE_PATH = join(PLUGIN_ROOT, 'metadata_cache.json');
const DEFAULT_STORAGE_ROOT = join(homedir(), 'Documents');
const PYTHON_EXE = process.env.DWS_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const DAILY_SCRIPT = join(PLUGIN_ROOT, 'daily_summary.py');
const NO_STORE = { 'Cache-Control': 'no-store, no-cache, must-revalidate' };

function readJson(filePath, fallback) {
  try {
    if (!existsSync(filePath)) return fallback;
    return JSON.parse(readFileSync(filePath, 'utf8'));
  } catch {
    return fallback;
  }
}

function writeJson(filePath, data) {
  mkdirSync(dirname(filePath), { recursive: true });
  writeFileSync(filePath, JSON.stringify(data, null, 2), 'utf8');
}

function sanitizeAccountKey(account) {
  const raw = String(account || '').trim();
  if (!raw) return 'default';
  return raw.replace(/[^A-Za-z0-9._@-]+/g, '_') || 'default';
}

let cachedLiveAccount = '';
let cachedLiveAccountAt = 0;

async function fetchCurrentAccount(force = false) {
  const now = Date.now();
  if (!force && cachedLiveAccount && now - cachedLiveAccountAt < 4000) {
    return cachedLiveAccount;
  }
  const lsAddr = String(process.env.ANTIGRAVITY_LS_ADDRESS || '').trim();
  const csrf = String(process.env.ANTIGRAVITY_CSRF_TOKEN || '').trim();
  if (lsAddr) {
    try {
      const headers = { 'Content-Type': 'application/json', 'Connect-Protocol-Version': '1' };
      if (csrf) headers['x-codeium-csrf-token'] = csrf;
      const res = await fetch(`http://${lsAddr}/exa.language_server_pb.LanguageServerService/GetUserStatus`, {
        method: 'POST',
        headers,
        body: '{}',
        signal: AbortSignal.timeout(1200),
      });
      if (res.ok) {
        const body = await res.json();
        const us = body?.userStatus || {};
        const email = String(us.email || us.name || '').trim();
        if (email) {
          cachedLiveAccount = email;
          cachedLiveAccountAt = now;
          return email;
        }
      }
    } catch {
      // Fallback to state.last_account below.
    }
  }
  const state = readJson(STATE_PATH, {});
  return String(state.last_account || 'default').trim() || 'default';
}

function resolveWorkspaceRoot(cfg) {
  const raw = String(cfg?.storage_root || cfg?.output_dir || DEFAULT_STORAGE_ROOT).trim();
  const baseName = raw.replace(/[\\/]+$/, '').split(/[\\/]/).pop()?.toLowerCase() || '';
  if (baseName === 'dailyworksummary' || baseName === 'daily-summaries') return raw;
  return join(raw, 'DailyWorkSummary');
}

function resolveWorkspaceDir(cfg, account = '') {
  const rootDir = resolveWorkspaceRoot(cfg);
  const accKey = sanitizeAccountKey(account || cachedLiveAccount || readJson(STATE_PATH, {}).last_account || 'default');
  const accountsRoot = join(rootDir, 'accounts');
  const accDir = join(accountsRoot, accKey);

  // Seamless one-time migration of legacy single-account files into the first detected account.
  const legacyStore = join(rootDir, 'summaries_store.json');
  if (existsSync(legacyStore) && !existsSync(accountsRoot)) {
    try {
      mkdirSync(accDir, { recursive: true });
      renameSync(legacyStore, join(accDir, 'summaries_store.json'));
      for (const f of readdirSync(rootDir)) {
        if (f.endsWith('.md')) renameSync(join(rootDir, f), join(accDir, f));
      }
    } catch {}
  }
  return accDir;
}

function getStorePath(cfg, account = '') {
  return join(resolveWorkspaceDir(cfg, account), 'summaries_store.json');
}

function listKnownAccounts(cfg, state, activeAccount) {
  const set = new Set();
  if (activeAccount && activeAccount !== 'default') set.add(activeAccount);
  for (const a of state?.known_accounts || []) {
    if (a) set.add(String(a));
  }
  for (const a of Object.keys(state?.accounts || {})) {
    if (a) set.add(a);
  }
  const accountsRoot = join(resolveWorkspaceRoot(cfg), 'accounts');
  if (existsSync(accountsRoot)) {
    try {
      for (const entry of readdirSync(accountsRoot, { withFileTypes: true })) {
        if (entry.isDirectory()) set.add(entry.name);
      }
    } catch {}
  }
  if (!set.size) set.add(activeAccount || 'default');
  return [...set];
}

function exportDayMarkdown(logicalDay, dayObj, outputDir) {
  mkdirSync(outputDir, { recursive: true });
  const outFile = join(outputDir, `${logicalDay}.md`);
  const entries = [...(dayObj.entries || [])].sort((a, b) => (a.last_ts || '').localeCompare(b.last_ts || ''));
  const lines = [`# ${logicalDay} 工作总结`, ''];
  const brief = String(dayObj.brief_summary || '').trim();
  if (brief) {
    lines.push('## 今日精简');
    for (const raw of brief.split(/\r?\n/)) {
      const s = raw.trim();
      if (s) lines.push(s);
    }
    lines.push('');
  }
  for (const item of entries) {
    const title = item.title || (item.conversation_id || '').slice(0, 8);
    const firstHm = (item.first_hm || item.first_ts || '').slice(11, 16);
    const lastHm = (item.last_hm || (item.last_ts || '').replace('T', ' ')).slice(11, 16);
    const timeRange = firstHm && firstHm !== lastHm ? `${firstHm}~${lastHm}` : lastHm;
    const turns = item.turn_count || 1;
    const project = item.project || '默认工作区';
    lines.push(`### [${project}] ${title} · ${timeRange}（${turns}次）`);
    for (const raw of String(item.summary || '').split(/\r?\n/)) {
      const s = raw.trim();
      if (s) lines.push(s.startsWith('-') ? s : `- ${s}`);
    }
    lines.push('');
  }
  const cheer = String(dayObj.cheer_quote || '').trim();
  if (cheer) lines.push('---', `> ${cheer}`, '');
  writeFileSync(outFile, lines.join('\n'), 'utf8');
}

function exportPeriodMarkdown(kind, periodObj, outputDir) {
  mkdirSync(outputDir, { recursive: true });
  const key = periodObj.key;
  const prefix = kind === 'weekly' ? 'weekly' : 'monthly';
  const label = kind === 'weekly'
    ? `${key} 周报（${periodObj.start_date || ''} ~ ${periodObj.end_date || ''}）`
    : `${key} 月报`;
  const lines = [
    `# ${label}`,
    '',
    `> 覆盖活跃天数：${periodObj.day_count || 0} 天 · 对话条目：${periodObj.conv_count || 0} 条`,
    '',
  ];
  for (const raw of String(periodObj.summary || '').split(/\r?\n/)) {
    const s = raw.trim();
    if (s) lines.push(s);
  }
  lines.push('');
  writeFileSync(join(outputDir, `${prefix}-${key}.md`), lines.join('\n'), 'utf8');
}

function findActiveConvId(metaItems, store) {
  const list = Object.values(metaItems || {}).filter(
    (v) => v?.id && !String(v.title || '').toLowerCase().includes('daily work summary')
  );
  if (list.length > 0) {
    list.sort((a, b) => String(b.updateTime || '').localeCompare(String(a.updateTime || '')));
    return list[0].id;
  }
  const days = Object.keys(store?.days || {}).sort().reverse();
  for (const dk of days) {
    const entries = store.days[dk]?.entries || [];
    if (entries.length > 0) return entries[entries.length - 1].conversation_id || '';
  }
  return '';
}

function isPluginOwnConv(title, project) {
  const p = String(project || '').toLowerCase();
  const t = String(title || '').toLowerCase();
  return p.startsWith('daily-work-summary') || t.startsWith('daily work summary');
}

function buildSidebarTree(store, metaItems) {
  const byId = new Map();
  for (const [cid, m] of Object.entries(metaItems || {})) {
    if (isPluginOwnConv(m.title, m.project)) continue;
    byId.set(cid, {
      conversation_id: cid,
      title: m.title || cid.slice(0, 8),
      project: m.project || '默认工作区',
      archived: Boolean(m.archived),
      last_ts: m.updateTime || '',
      has_summary: false,
    });
  }
  for (const dayObj of Object.values(store?.days || {})) {
    for (const e of dayObj.entries || []) {
      const cid = e.conversation_id;
      if (!cid) continue;
      if (!byId.has(cid)) {
        byId.set(cid, {
          conversation_id: cid,
          title: e.title || cid.slice(0, 8),
          project: e.project || '默认工作区',
          archived: Boolean(e.archived),
          last_ts: e.last_ts || '',
          has_summary: true,
        });
      } else {
        const cur = byId.get(cid);
        cur.has_summary = true;
        if ((e.last_ts || '') > (cur.last_ts || '')) cur.last_ts = e.last_ts;
      }
    }
  }
  const byProj = new Map();
  for (const c of byId.values()) {
    if (!byProj.has(c.project)) byProj.set(c.project, []);
    byProj.get(c.project).push(c);
  }
  return [...byProj.keys()].sort().map((project) => ({
    project,
    conversations: byProj.get(project).sort((a, b) => String(b.last_ts || '').localeCompare(String(a.last_ts || ''))),
  }));
}

function getFastState(pendingConvs = -1, pendingTurns = -1, requestedAccount = '', activeAccount = '') {
  const cfg = readJson(CONFIG_PATH, {});
  const state = readJson(STATE_PATH, {});
  const activeAcc = String(activeAccount || cachedLiveAccount || state.last_account || 'default').trim() || 'default';
  const currentAcc = String(requestedAccount || activeAcc).trim() || activeAcc;
  const wsDir = resolveWorkspaceDir(cfg, currentAcc);
  const storePath = getStorePath(cfg, currentAcc);
  const fallbackStorePath = join(PLUGIN_ROOT, 'summaries_store.json');
  const store = existsSync(storePath) ? readJson(storePath, { days: {} }) : (currentAcc === activeAcc && existsSync(fallbackStorePath) ? readJson(fallbackStorePath, { days: {} }) : { days: {} });
  const accState = (state.accounts && typeof state.accounts === 'object') ? (state.accounts[currentAcc] || {}) : state;
  const metaItems = readJson(META_CACHE_PATH, { items: {} }).items || {};
  const brainDir = String(cfg.brain_dir || join(homedir(), '.gemini', 'antigravity', 'brain'));
  for (const dayObj of Object.values(store?.days || {})) {
    for (const e of dayObj.entries || []) {
      const cid = e.conversation_id;
      if (!cid) continue;
      if (metaItems[cid]) e.archived = Boolean(metaItems[cid].archived);
      e.deleted = !existsSync(join(brainDir, cid));
    }
  }
  return {
    config: {
      target_hour: Number(cfg.target_hour ?? 18),
      target_minute: Number(cfg.target_minute ?? 0),
      sleep_gap_hours: Number(cfg.sleep_gap_hours ?? 4),
      enable_cheer_quote: cfg.enable_cheer_quote !== false,
      show_cheer_in_detail: cfg.show_cheer_in_detail !== false,
      show_cheer_in_brief: cfg.show_cheer_in_brief !== false,
      collapse_archived: cfg.collapse_archived !== false,
      auto_archive_summary_conv: Boolean(cfg.auto_archive_summary_conv),
      auto_catchup_on_startup: cfg.auto_catchup_on_startup !== false,
      ui_lang: cfg.ui_lang === 'en' ? 'en' : 'zh',
      enable_auto_weekly: Boolean(cfg.enable_auto_weekly),
      storage_root: cfg.storage_root || cfg.output_dir || DEFAULT_STORAGE_ROOT,
      resolved_dir: wsDir,
      summary_prompt_template: cfg.summary_prompt_template || '',
      brief_prompt_template: cfg.brief_prompt_template || '',
      weekly_prompt_template: cfg.weekly_prompt_template || '',
      cheer_prompt_template: cfg.cheer_prompt_template || '',
      summary_prompt_template_en: cfg.summary_prompt_template_en || '',
      brief_prompt_template_en: cfg.brief_prompt_template_en || '',
      weekly_prompt_template_en: cfg.weekly_prompt_template_en || '',
      cheer_prompt_template_en: cfg.cheer_prompt_template_en || '',
      api_provider: cfg.api_provider || 'antigravity',
      antigravity_model: cfg.antigravity_model || 'gemini-helium',
      antigravity_effort: cfg.antigravity_effort || 'medium',
      api_base_url: cfg.api_base_url || '',
      api_key: cfg.api_key || '',
      api_model: cfg.api_model || 'gpt-4o-mini',
    },
    state: {
      last_cutoff_iso: accState.last_cutoff_iso || '',
      pending_conversations: pendingConvs,
      pending_turns: pendingTurns,
    },
    account: {
      current: currentAcc,
      active: activeAcc,
      known: listKnownAccounts(cfg, state, activeAcc),
    },
    active_conversation_id: findActiveConvId(metaItems, store),
    sidebar_tree: buildSidebarTree(store, metaItems),
    store,
  };
}

function runPython(args) {
  return new Promise((resolve, reject) => {
    execFile(PYTHON_EXE, [DAILY_SCRIPT, ...args], { env: process.env, timeout: 25000 }, (err, stdout, stderr) => {
      if (err) return reject(new Error(stderr || err.message));
      resolve(stdout.trim());
    });
  });
}

const app = new SidecarApp();

app.page('/', () => {
  const html = readFileSync(join(PANEL_DIR, 'index.html'), 'utf8');
  return new Response(html, { contentType: 'text/html; charset=utf-8', headers: NO_STORE });
});

let lastAutoCheckedAccount = '';

app.api('/api/state', async (_data, req) => {
  const activeAcc = await fetchCurrentAccount();
  let reqAcc = '';
  try {
    const u = new URL(req?.url || '/', 'http://localhost');
    reqAcc = String(u.searchParams.get('account') || '').trim();
  } catch {}
  if (activeAcc && activeAcc !== lastAutoCheckedAccount) {
    const prev = lastAutoCheckedAccount;
    lastAutoCheckedAccount = activeAcc;
    if (prev) {
      const cfg = readJson(CONFIG_PATH, {});
      if (cfg.auto_catchup_on_startup !== false) {
        void runScheduledChecks(activeAcc);
      }
    }
  }
  return getFastState(-1, -1, reqAcc || activeAcc, activeAcc);
}, 'GET');

app.api('/api/scan', async (data) => {
  const activeAcc = await fetchCurrentAccount(true);
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  try {
    const out = await runPython(['--account', acc, '--extract-only']);
    const meta = out ? JSON.parse(out) : {};
    const convs = meta.should_run ? Number(meta.conversation_count || 0) : 0;
    const turns = meta.should_run ? Number(meta.turn_count || 0) : 0;
    return getFastState(convs, turns, acc, activeAcc);
  } catch (err) {
    return { ...getFastState(-1, -1, acc, activeAcc), error: err.message };
  }
}, 'POST');

app.api('/api/edit', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {} });
  const dayObj = store.days?.[data.logical_day];
  if (dayObj) {
    const entry = (dayObj.entries || []).find((e) => e.conversation_id === data.conversation_id);
    if (entry) {
      if (!entry.original_summary) entry.original_summary = entry.summary || '';
      entry.summary = String(data.new_summary || '').trim();
      entry.edited = entry.summary !== entry.original_summary;
      exportDayMarkdown(data.logical_day, dayObj, resolveWorkspaceDir(cfg, acc));
      writeJson(storePath, store);
    }
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/restore', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {} });
  const dayObj = store.days?.[data.logical_day];
  if (dayObj) {
    const entry = (dayObj.entries || []).find((e) => e.conversation_id === data.conversation_id);
    if (entry && entry.original_summary) {
      entry.summary = entry.original_summary;
      entry.edited = false;
      exportDayMarkdown(data.logical_day, dayObj, resolveWorkspaceDir(cfg, acc));
      writeJson(storePath, store);
    }
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/edit-brief', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {} });
  const dayObj = store.days?.[data.logical_day];
  if (dayObj) {
    if (!dayObj.original_brief_summary) dayObj.original_brief_summary = dayObj.brief_summary || '';
    dayObj.brief_summary = String(data.new_brief || '').trim();
    dayObj.brief_edited = dayObj.brief_summary !== dayObj.original_brief_summary;
    exportDayMarkdown(data.logical_day, dayObj, resolveWorkspaceDir(cfg, acc));
    writeJson(storePath, store);
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/restore-brief', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {} });
  const dayObj = store.days?.[data.logical_day];
  if (dayObj && dayObj.original_brief_summary) {
    dayObj.brief_summary = dayObj.original_brief_summary;
    dayObj.brief_edited = false;
    exportDayMarkdown(data.logical_day, dayObj, resolveWorkspaceDir(cfg, acc));
    writeJson(storePath, store);
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/regen-brief', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const day = String(data?.logical_day || '').trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) {
    return { status: 'error', message: '日期格式无效。' };
  }
  try {
    const out = await runPython(['--account', acc, '--regen-brief', day]);
    const meta = out ? JSON.parse(out) : {};
    if (meta.status === 'done') {
      return {
        status: 'done',
        dash: getFastState(-1, -1, acc, activeAcc),
        message: `✅ 已重新生成 ${day} 的每日精简总结！`,
      };
    }
    if (meta.status === 'empty') {
      return { status: 'empty', message: meta.message || `${day} 暂无对话条目。` };
    }
    return {
      status: 'ok',
      message: `已在后台触发重算 ${day} 的精简总结，完成后将自动刷新提示。`,
    };
  } catch (err) {
    return { status: 'error', message: `重算失败：${err.message}` };
  }
}, 'POST');

app.api('/api/generate-period', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const kind = data?.kind === 'monthly' ? 'monthly' : 'weekly';
  const key = String(data?.key || '').trim();
  if (!key) return { status: 'error', message: '缺少周期标识。' };
  const label = kind === 'weekly' ? '周报' : '月报';
  try {
    const out = await runPython(['--account', acc, '--period-kind', kind, '--period-key', key]);
    const meta = out ? JSON.parse(out) : {};
    if (meta.status === 'done') {
      return {
        status: 'done',
        dash: getFastState(-1, -1, acc, activeAcc),
        message: `✅ 已生成 ${key} ${label}！`,
      };
    }
    if (meta.status === 'empty') {
      return { status: 'empty', message: meta.message || `${key} 暂无日报数据。` };
    }
    return {
      status: 'ok',
      message: `已在后台触发生成 ${key} ${label}，完成后将自动刷新提示。`,
    };
  } catch (err) {
    return { status: 'error', message: `生成${label}失败：${err.message}` };
  }
}, 'POST');

app.api('/api/edit-period', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const kind = data?.kind === 'monthly' ? 'monthly' : 'weekly';
  const key = String(data?.key || '').trim();
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {}, periods: {} });
  const obj = store.periods?.[kind]?.[key];
  if (obj) {
    if (!obj.original_summary) obj.original_summary = obj.summary || '';
    obj.summary = String(data.new_summary || '').trim();
    obj.edited = obj.summary !== obj.original_summary;
    exportPeriodMarkdown(kind, obj, resolveWorkspaceDir(cfg, acc));
    writeJson(storePath, store);
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/restore-period', async (data) => {
  const activeAcc = await fetchCurrentAccount();
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const kind = data?.kind === 'monthly' ? 'monthly' : 'weekly';
  const key = String(data?.key || '').trim();
  const cfg = readJson(CONFIG_PATH, {});
  const storePath = getStorePath(cfg, acc);
  const store = readJson(storePath, { days: {}, periods: {} });
  const obj = store.periods?.[kind]?.[key];
  if (obj && obj.original_summary) {
    obj.summary = obj.original_summary;
    obj.edited = false;
    exportPeriodMarkdown(kind, obj, resolveWorkspaceDir(cfg, acc));
    writeJson(storePath, store);
  }
  return getFastState(-1, -1, acc, activeAcc);
}, 'POST');

app.api('/api/config', (data) => {
  const cfg = readJson(CONFIG_PATH, {});
  const oldStorePath = existsSync(getStorePath(cfg)) ? getStorePath(cfg) : join(PLUGIN_ROOT, 'summaries_store.json');
  cfg.target_hour = Math.max(0, Math.min(23, Number(data.target_hour ?? 18)));
  cfg.target_minute = Math.max(0, Math.min(59, Number(data.target_minute ?? 0)));
  cfg.sleep_gap_hours = Math.max(1, Math.min(12, Number(data.sleep_gap_hours ?? 4)));
  cfg.enable_cheer_quote = Boolean(data.enable_cheer_quote);
  cfg.show_cheer_in_detail = data.show_cheer_in_detail !== false;
  cfg.show_cheer_in_brief = data.show_cheer_in_brief !== false;
  cfg.collapse_archived = Boolean(data.collapse_archived);
  cfg.auto_archive_summary_conv = Boolean(data.auto_archive_summary_conv);
  cfg.auto_catchup_on_startup = data.auto_catchup_on_startup !== false;
  cfg.ui_lang = data.ui_lang === 'en' ? 'en' : 'zh';
  cfg.enable_auto_weekly = Boolean(data.enable_auto_weekly);
  if (String(data.storage_root || '').trim()) {
    cfg.storage_root = String(data.storage_root).trim();
    const wsDir = resolveWorkspaceDir(cfg);
    mkdirSync(wsDir, { recursive: true });
    const newStorePath = getStorePath(cfg);
    if (newStorePath !== oldStorePath && existsSync(oldStorePath) && !existsSync(newStorePath)) {
      writeJson(newStorePath, readJson(oldStorePath, { days: {} }));
    }
  }
  if (String(data.summary_prompt_template || '').trim()) {
    cfg.summary_prompt_template = String(data.summary_prompt_template).trim();
  }
  if (String(data.brief_prompt_template || '').trim()) {
    cfg.brief_prompt_template = String(data.brief_prompt_template).trim();
  }
  if (String(data.weekly_prompt_template || '').trim()) {
    cfg.weekly_prompt_template = String(data.weekly_prompt_template).trim();
  }
  if (String(data.cheer_prompt_template || '').trim()) {
    cfg.cheer_prompt_template = String(data.cheer_prompt_template).trim();
  }
  for (const k of ['summary_prompt_template_en', 'brief_prompt_template_en', 'weekly_prompt_template_en', 'cheer_prompt_template_en']) {
    if (typeof data[k] === 'string' && data[k].trim()) {
      cfg[k] = data[k].trim();
    }
  }
  cfg.api_provider = data.api_provider === 'openai' ? 'openai' : 'antigravity';
  if (String(data.antigravity_model || '').trim()) {
    cfg.antigravity_model = String(data.antigravity_model).trim();
  }
  if (String(data.antigravity_effort || '').trim()) {
    cfg.antigravity_effort = String(data.antigravity_effort).trim();
  }
  cfg.api_base_url = String(data.api_base_url || '').trim();
  cfg.api_key = String(data.api_key || '').trim();
  cfg.api_model = String(data.api_model || 'gpt-4o-mini').trim();
  writeJson(CONFIG_PATH, cfg);
  return getFastState(-1, -1);
}, 'POST');

app.api('/api/run', async (data) => {
  const activeAcc = await fetchCurrentAccount(true);
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  try {
    const out = await runPython(['--account', acc, '--extract-only']);
    const meta = out ? JSON.parse(out) : {};
    if (!meta.should_run) {
      return { status: 'empty', message: '自上次总结以来暂无新对话。' };
    }
    const cfg = readJson(CONFIG_PATH, {});
    await runPython(['--account', acc, '--force']);
    if (cfg.api_provider === 'openai') {
      return {
        status: 'done',
        dash: getFastState(0, 0, acc, activeAcc),
        message: `已通过第三方 API 静默完成总结（${meta.conversation_count || 0} 个对话），结果已刷新。`,
      };
    }
    return {
      status: 'ok',
      conversation_count: meta.conversation_count || 0,
      message: `已在后台独立对话触发总结（${meta.conversation_count || 0} 个对话），完成后点刷新即可查看。`,
    };
  } catch (err) {
    return { status: 'error', message: `触发失败：${err.message}` };
  }
}, 'POST');

app.api('/api/backfill', async (data) => {
  const activeAcc = await fetchCurrentAccount(true);
  const acc = String(data?.account || activeAcc).trim() || activeAcc;
  const isAll = Boolean(data?.all);
  const days = Math.max(1, Math.min(365, Number(data?.days || 3)));
  const scopeArgs = isAll ? ['--account', acc, '--backfill-all'] : ['--account', acc, '--backfill-days', String(days)];
  const scopeText = isAll ? '全部历史日志' : `最近 ${days} 天`;
  try {
    const out = await runPython([...scopeArgs, '--extract-only']);
    const meta = out ? JSON.parse(out) : {};
    if (!meta.should_run) {
      return { status: 'empty', message: `${scopeText}中没有未总结的历史对话。` };
    }
    const cfg = readJson(CONFIG_PATH, {});
    await runPython(scopeArgs);
    if (cfg.api_provider === 'openai') {
      return {
        status: 'done',
        dash: getFastState(-1, -1, acc, activeAcc),
        message: `已通过第三方 API 补量总结${scopeText}的 ${meta.conversation_count || 0} 个历史对话。`,
      };
    }
    return {
      status: 'ok',
      message: `已在后台触发${scopeText}的补量总结（${meta.conversation_count || 0} 个对话），完成后自动刷新。`,
    };
  } catch (err) {
    return { status: 'error', message: `补量失败：${err.message}` };
  }
}, 'POST');

async function resolveOwnBaseUrl() {
  const lsAddr = String(process.env.ANTIGRAVITY_LS_ADDRESS || 'localhost:5387').trim();
  const csrf = String(process.env.ANTIGRAVITY_CSRF_TOKEN || '').trim();
  const headers = { 'Content-Type': 'application/json' };
  if (csrf) headers['x-codeium-csrf-token'] = csrf;
  const res = await fetch(`http://${lsAddr}/exa.language_server_pb.LanguageServerService/GetSidecars`, {
    method: 'POST',
    headers,
    body: '{}',
  });
  if (!res.ok) return '';
  const body = await res.json();
  const mine = (body.sidecars || []).find((s) => s.sidecarId === 'daily-work-summary/panel');
  return String(mine?.baseUrl || '').trim();
}

app.api('/api/open-browser', async (data) => {
  let url = '';
  try {
    const base = await resolveOwnBaseUrl();
    if (base) {
      const u = new URL(base);
      u.searchParams.set('mode', 'sidebar');
      url = u.toString();
    }
  } catch {
    // Fallback to client URL below.
  }
  if (!url) {
    const clientUrl = String(data?.url || '').trim();
    if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|\?|$)/i.test(clientUrl)) {
      url = clientUrl;
    }
  }
  if (!url) return { status: 'error', message: '无法获取本地服务地址' };
  const safeUrl = url.replace(/'/g, "''");
  execFile(
    'powershell.exe',
    ['-NoProfile', '-WindowStyle', 'Hidden', '-Command', `Start-Process '${safeUrl}'`],
    { windowsHide: true },
    () => {}
  );
  return { status: 'ok', url };
}, 'POST');

async function runScheduledChecks(explicitAcc = '') {
  const acc = explicitAcc || (await fetchCurrentAccount(true));
  lastAutoCheckedAccount = acc;
  void runPython(['--account', acc]).catch(() => {});
  void runPython(['--account', acc, '--check-auto-weekly']).catch(() => {});
}

// Startup catch-up check (delayed 3s so panel opens instantaneously without blocking).
const startupTimer = setTimeout(() => {
  const cfg = readJson(CONFIG_PATH, {});
  if (cfg.auto_catchup_on_startup !== false) {
    void runScheduledChecks();
  }
}, 3000);
startupTimer.unref?.();

// Background 10-min heartbeat for scheduled daily summary, missed-run catch-up & auto weekly summary.
const timer = setInterval(() => { void runScheduledChecks(); }, 600_000);
timer.unref?.();

app.run();
