'use strict';

const byId = (id) => document.getElementById(id);
const view = Object.fromEntries(Array.from(document.querySelectorAll('[id]'), (el) => [el.id, el]));
const date = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const size = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 });
let user = null;
let revision = 0;
let polling = 0;
let listing = false;
let rendered = null;
let membersPage = 1;
let resetMember = null;

async function api(path, data) {
  const options = { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(12000) };
  if (data !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(data);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error('连接失败，请稍后重试。');
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(typeof result.detail === 'string' ? result.detail : '请求失败，请稍后重试。'), { status: response.status });
  }
  return result;
}

function status(id, message = '', success = false) {
  const el = byId(id);
  if (el.textContent !== message) el.textContent = message;
  el.classList.toggle('ok', success);
}

function settings(open) {
  if (user?.setup_required) open = true;
  view.settings.hidden = !open;
  view['account-button'].setAttribute('aria-expanded', String(open));
  if (!open) {
    view['password-form'].reset();
    status('password-status');
  }
  view['admin-email'].value = user?.role === 'admin' ? user.name : '';
}

function show(account, message = '', focus = false) {
  revision += 1;
  user = account;
  const name = account?.name;
  const admin = account?.role === 'admin';
  rendered = null;
  window.clearTimeout(polling);
  view.account.hidden = view.workspace.hidden = !name;
  view.login.hidden = Boolean(name);
  view.retry.hidden = true;
  view.name.textContent = name || '';
  view['member-tools'].hidden = admin;
  view['admin-members'].hidden = !admin || account.setup_required;
  view['admin-email-field'].hidden = !admin;
  view['admin-email'].required = admin;
  view['admin-email'].disabled = !admin;
  view['account-button'].hidden = Boolean(account?.setup_required);
  view['workspace-kind'].textContent = admin ? '管理员控制台' : '成员工作台';
  view.title.textContent = admin ? (account.setup_required ? '完善管理员账号' : '管理成员与账号') : '下载公开 MP4 视频';
  view['workspace-hint'].textContent = admin ? (account.setup_required ?
    '初始账号已自动生成。请先换成自己的邮箱和新密码，保存后重新登录。' :
    '在此创建和管理成员，也可以通过账号设置修改管理员邮箱和密码。') : '粘贴视频链接，处理完成后即可下载。';
  view['settings-title'].textContent = admin ? '修改管理员邮箱和密码' : '更改密码';
  status('notice', message);
  status('login-status');
  status('job-status');
  status('jobs-notice');
  view.jobs.replaceChildren();
  view['job-form'].reset();
  view['login-form'].reset();
  view['member-form'].reset();
  view['member-reset-form'].reset();
  view['member-reset-form'].hidden = true;
  resetMember = null;
  membersPage = 1;
  view.members.replaceChildren();
  status('member-status');
  status('members-notice');
  settings(false);
  if (focus) (name ? view.title : view.username).focus();
  if (name && !admin) refresh();
  if (admin && !account.setup_required) loadMembers();
}

let connectRevision = 0;
async function connect() {
  const attempt = ++connectRevision;
  view.retry.hidden = true;
  status('notice', '正在连接…');
  try {
    const result = await api('/api/me');
    if (attempt === connectRevision) show(result);
  } catch (error) {
    if (attempt !== connectRevision) return;
    if (error.status === 401) show(null);
    else {
      status('notice', error.message);
      view.retry.hidden = false;
    }
  }
}

function node(tag, css, text) {
  const el = document.createElement(tag);
  el.className = css;
  el.textContent = text;
  return el;
}

function draw(jobs) {
  const fingerprint = JSON.stringify(jobs);
  if (rendered === fingerprint) return;
  rendered = fingerprint;
  const active = document.activeElement.closest('a[data-job]');
  let replacement = null;
  view.jobs.replaceChildren(...jobs.map((job) => {
    const info = document.createElement('div');
    const ready = job.status === 'ready';
    const parts = [job.platform, job.quality === 'auto' ? '可用最高' : '最高 ' + job.quality + 'p', date.format(job.created * 1000)];
    if (ready) parts.push(size.format(job.size / (1024 * 1024)) + ' MB');
    else parts.push(job.status === 'running' ? '处理中…' : '未下载成功。源站可能限制访问，或没有符合条件的 MP4。');
    info.append(node('strong', 'task-name', job.title || job.platform + ' 视频'), node('span', 'task-meta', parts.join(' · ')));
    const item = node('li', 'task', '');
    item.append(info);
    if (ready && /^[0-9a-f]{32}$/.test(job.id)) {
      const link = node('a', 'download', '下载 MP4');
      link.href = '/api/jobs/' + job.id + '/file';
      link.download = '';
      link.dataset.job = job.id;
      link.setAttribute('aria-label', '下载 ' + (job.title || job.platform + ' 视频'));
      item.append(link);
      if (active?.dataset.job === job.id) replacement = link;
    }
    return item;
  }));
  if (active) (replacement || view.refresh).focus();
}

async function refresh() {
  window.clearTimeout(polling);
  if (!user || user.role === 'admin' || listing) return;
  const generation = revision;
  listing = true;
  let delay = 4500;
  try {
    const { jobs } = await api('/api/jobs');
    if (generation !== revision) return;
    draw(jobs);
    status('jobs-notice', jobs.length ? '' : '还没有任务。');
    delay = jobs.some((job) => job.status === 'running') ? 2000 : 15000;
  } catch (error) {
    if (generation !== revision) return;
    if (error.status === 401) show(null, '登录已过期或账号已停用，请重新登录。', true);
    else status('jobs-notice', error.message);
  } finally {
    listing = false;
    if (user && user.role !== 'admin') polling = window.setTimeout(refresh, generation === revision ? delay : 0);
  }
}

function submit(formId, statusId, handler) {
  const form = byId(formId);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type=submit]');
    if (button.disabled) return;
    button.disabled = true;
    const generation = revision;
    status(statusId);
    try {
      await handler(generation);
    } catch (error) {
      if (generation !== revision) return;
      if (error.status === 401 && user) show(null, '登录已过期或账号已停用，请重新登录。', true);
      else status(statusId, error.message);
    } finally {
      button.disabled = false;
    }
  });
}

submit('login-form', 'login-status', async (generation) => {
  const payload = { username: view.username.value, password: view.password.value };
  view.password.value = '';
  const result = await api('/api/login', payload);
  if (generation === revision) show(result, '', true);
});

submit('password-form', 'password-status', async (generation) => {
  const next = view['new-password'].value;
  if (next !== view['confirm-password'].value) throw new Error('两次新密码不一致。');
  checkPassword(next);
  const payload = { current: view['current-password'].value, new: next };
  const admin = user?.role === 'admin';
  if (admin) payload.email = view['admin-email'].value.trim();
  await api(admin ? '/api/admin/profile' : '/api/password', payload);
  if (generation === revision) show(null, admin ? '管理员邮箱和密码已更新，请用新账号重新登录。' : '密码已更新，请用新密码登录。', true);
});

function checkPassword(value) {
  if (Array.from(value).length < 12 || new TextEncoder().encode(value).length > 64 || !value.trim()) {
    throw new Error('密码至少 12 个字符，最多 64 字节。请修改后重试，已填写的信息会保留。');
  }
}

async function loadMembers() {
  const generation = revision;
  status('members-notice', '正在读取成员…');
  try {
    const result = await api('/api/admin/members?page=' + membersPage);
    if (generation !== revision) return;
    view.members.replaceChildren(...result.members.map((member) => {
      const row = node('li', 'task', '');
      row.append(node('strong', 'task-name', member.username), node('span', 'task-meta', member.enabled ? '已启用' : '已停用'));
      const actions = node('div', 'member-actions', '');
      const toggle = node('button', '', member.enabled ? '停用' : '启用');
      toggle.type = 'button';
      toggle.addEventListener('click', async () => {
        toggle.disabled = true;
        try {
          await api('/api/admin/members', { action: member.enabled ? 'disable' : 'enable', record: member.id });
          if (generation === revision) await loadMembers();
        } catch (error) {
          if (generation === revision) status('members-notice', error.message);
        } finally { toggle.disabled = false; }
      });
      const reset = node('button', '', '重置密码');
      reset.type = 'button';
      reset.addEventListener('click', () => {
        resetMember = member.id;
        view['member-reset-title'].textContent = '重置 ' + member.username + ' 的密码';
        view['member-reset-form'].reset();
        view['member-reset-form'].hidden = false;
        status('member-reset-status');
        view['member-new-password'].focus();
      });
      actions.append(toggle, reset);
      row.append(actions);
      return row;
    }));
    status('members-notice', result.members.length ? '' : '还没有成员，可以在上方创建。');
    view['members-page'].textContent = '第 ' + result.page + ' / ' + Math.max(1, result.pages) + ' 页';
    view['members-prev'].disabled = result.page <= 1;
    view['members-next'].disabled = result.page >= result.pages;
  } catch (error) {
    if (generation !== revision) return;
    if (error.status === 401) show(null, '登录已过期，请重新登录。', true);
    else status('members-notice', error.message);
  }
}

submit('member-form', 'member-status', async (generation) => {
  checkPassword(view['member-password'].value);
  await api('/api/admin/members', { action: 'create', username: view['member-username'].value, password: view['member-password'].value });
  if (generation !== revision) return;
  view['member-form'].reset();
  status('member-status', '成员已创建，请私下发送账号和初始密码。', true);
  membersPage = 1;
  await loadMembers();
});

submit('member-reset-form', 'member-reset-status', async (generation) => {
  checkPassword(view['member-new-password'].value);
  await api('/api/admin/members', { action: 'password', record: resetMember, password: view['member-new-password'].value });
  if (generation !== revision) return;
  view['member-reset-form'].reset();
  status('member-reset-status', '成员密码已更新，旧登录已失效。', true);
});
view['member-reset-cancel'].addEventListener('click', () => {
  view['member-reset-form'].reset();
  view['member-reset-form'].hidden = true;
  resetMember = null;
});
view['members-refresh'].addEventListener('click', loadMembers);
view['members-prev'].addEventListener('click', () => { if (membersPage > 1) { membersPage -= 1; loadMembers(); } });
view['members-next'].addEventListener('click', () => { membersPage += 1; loadMembers(); });

submit('job-form', 'job-status', async (generation) => {
  await api('/api/jobs', { url: view.url.value.trim(), quality: view.quality.value });
  if (generation !== revision) return;
  view.url.value = '';
  status('job-status', '任务已提交。', true);
  refresh();
});

view['account-button'].addEventListener('click', () => {
  const open = view.settings.hidden;
  settings(open);
  if (open) view['current-password'].focus();
});
view.logout.addEventListener('click', async () => {
  view.logout.disabled = true;
  const generation = revision;
  try {
    await api('/api/logout', {});
    if (generation === revision) show(null, '已退出登录。', true);
  } catch (error) {
    if (generation !== revision) return;
    if (error.status === 401) show(null, '已退出登录。', true);
    else status('notice', error.message);
  } finally {
    view.logout.disabled = false;
  }
});
view.refresh.addEventListener('click', refresh);
view.retry.addEventListener('click', connect);
window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
connect();
