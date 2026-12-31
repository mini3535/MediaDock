'use strict';

const $ = (id) => document.getElementById(id);
const date = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 });
const bytes = (n) => n >= 2 ** 30 ? amount.format(n / 2 ** 30) + ' GiB' : n >= 2 ** 20 ? amount.format(n / 2 ** 20) + ' MiB' : n >= 1024 ? amount.format(n / 1024) + ' KiB' : n + ' B';
const stamp = (s) => date.format(s * 1000);
const timeLeft = (s) => Math.floor(s / 60) + ' 分 ' + String(s % 60).padStart(2, '0') + ' 秒';
const local = ['localhost', '127.0.0.1'].includes(location.hostname);
$('insecure').hidden = location.protocol === 'https:' || local;
let user, editMember, selectedJob;
let revision = 0, page = 1, memberRevision = 0, jobRevision = 0, linksRevision = 0;
let polling, typing, searching, parsedText, choices = [];

async function api(path, data) {
  const options = { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(12000) };
  if (data !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(data);
  }
  let response;
  try { response = await fetch(path, options); }
  catch { throw new Error('连接失败，请稍后重试。'); }
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(typeof result.detail === 'string' ? result.detail : '请求失败，请稍后重试。'), { status: response.status });
  }
  return result;
}

function status(id, message = '', success = false) {
  const el = $(id);
  if (el.textContent !== message) el.textContent = message;
  el.classList.toggle('ok', success);
}

function node(tag, css = '', text = '') {
  const el = document.createElement(tag);
  el.className = css;
  el.textContent = text;
  return el;
}

function button(text, fn, css = '') {
  const action = node('button', css, text);
  action.type = 'button';
  action.addEventListener('click', fn);
  return action;
}

function failed(id, error) {
  if (error.status === 401 && user) show(null, error.message, true);
  else status(id, error.message);
}

function submit(formId, statusId, handler) {
  const form = $(formId);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const action = form.querySelector('button[type=submit]');
    if (action.disabled) return;
    action.disabled = true;
    const generation = revision;
    status(statusId);
    try { await handler(generation); }
    catch (error) { if (generation === revision) failed(statusId, error); }
    finally { action.disabled = false; }
  });
}

function settings(open) {
  if (user?.setup_required) open = true;
  $('settings').hidden = !open;
  $('account-button').setAttribute('aria-expanded', String(open));
  if (!open) {
    $('password-form').reset();
    status('password-status');
  }
  $('admin-email').value = user?.role === 'admin' ? user.name : '';
}

function show(account, message = '', focus = false) {
  revision++;
  linksRevision++;
  jobRevision++;
  memberRevision++;
  user = account;
  const admin = account?.role === 'admin';
  const setup = Boolean(account?.setup_required);
  [polling, typing, searching].forEach(clearTimeout);
  $('account').hidden = $('workspace').hidden = !account;
  $('login').hidden = Boolean(account);
  $('retry').hidden = true;
  $('name').textContent = account?.name || '';
  $('member-tools').hidden = !account || admin || setup;
  $('admin-tools').hidden = !admin || setup;
  $('admin-email-field').hidden = !admin;
  $('admin-email').required = admin;
  $('admin-email').disabled = !admin;
  $('account-button').hidden = setup;
  $('workspace-kind').textContent = admin ? '管理员控制台' : '成员工作台';
  $('title').textContent = admin ? (setup ? '完善管理员账号' : '管理成员与服务') : (setup ? '设置自己的密码' : '下载公开作品');
  $('workspace-hint').textContent = setup ? (admin ? '请把自动生成的邮箱和密码换成自己的，保存后重新登录。' :
    '这是你的初始密码。请先换成只有你知道的密码，重新登录后就能下载。') : admin ? '给成员开通账号，管理使用期限和每日下载次数。' : '';
  $('settings-title').textContent = admin ? '修改管理员邮箱和密码' : '更改密码';
  $('current-label').textContent = setup ? '初始密码' : '当前密码';
  status('notice', message, Boolean(message));
  for (const id of ['login-status', 'job-status', 'jobs-notice', 'member-status', 'members-notice', 'recognized', 'service-status']) status(id);
  for (const id of ['login-form', 'job-form', 'member-form', 'member-edit-form', 'password-form']) $(id).reset();
  for (const id of ['jobs', 'members', 'metrics', 'certificate', 'backups', 'link-select']) $(id).replaceChildren();
  $('link-choice').hidden = true;
  $('member-dialog').close();
  $('member-search').value = '';
  dismiss();
  page = 1;
  editMember = selectedJob = parsedText = null;
  choices = [];
  settings(false);
  if (focus) (account ? $('title') : $('username')).focus();
  if (account && !admin && !setup) {
    usage(account);
    identify().catch(() => {});
    refresh();
  }
  if (admin && !setup) tab(false);
}

async function connect() {
  $('retry').hidden = true;
  status('notice', '正在连接…');
  try { show(await api('/api/me')); }
  catch (error) {
    if (error.status === 401) show(null);
    else { status('notice', error.message); $('retry').hidden = false; }
  }
}

submit('login-form', 'login-status', async (generation) => {
  const payload = { username: $('username').value, password: $('password').value };
  $('password').value = '';
  const result = await api('/api/login', payload);
  if (generation === revision) show(result, '', true);
});

submit('password-form', 'password-status', async (generation) => {
  const next = $('new-password').value;
  if (next !== $('confirm-password').value) throw new Error('两次新密码不一致。');
  if (Array.from(next).length < 12 || new TextEncoder().encode(next).length > 64 || !next.trim()) {
    throw new Error('密码至少 12 个字符，最多 64 字节。请修改后重试。');
  }
  const payload = { current: $('current-password').value, new: next };
  const admin = user.role === 'admin';
  if (admin) payload.email = $('admin-email').value.trim();
  await api(admin ? '/api/admin/profile' : '/api/password', payload);
  if (generation === revision) {
    const login = admin ? payload.email : user.name;
    show(null, admin ? '管理员邮箱和密码已更新，请用新账号登录。' : '密码已更新，请用新密码登录。');
    $('username').value = login;
    $('password').focus();
  }
});

function tab(service) {
  $('admin-members').hidden = service;
  $('service').hidden = !service;
  $('members-tab').setAttribute('aria-pressed', String(!service));
  $('service-tab').setAttribute('aria-pressed', String(service));
  if (service) loadService();
  else loadMembers();
}

function dismiss() {
  $('invitation').hidden = true;
  $('invite-password').value = '';
  $('invite-password').type = 'password';
  $('invite-text').textContent = '';
  $('reveal-password').textContent = '显示';
  status('copy-status');
}

function invite(result) {
  dismiss();
  $('invitation').hidden = false;
  $('secret-area').hidden = !result.initial_password;
  $('invite-title').textContent = result.username + ' 的登录说明';
  $('invite-text').textContent = '请打开 ' + location.origin + ' ，用用户名 ' + result.username +
    ' 登录。初始密码会单独发给你。第一次登录请设置自己的密码，再粘贴公开作品链接。';
  $('invite-password').value = result.initial_password || '';
  $('copy-invite').disabled = local;
  if (local) status('copy-status', '本站仅使用本机地址，请先在服务器配置能分享的网址。');
  else if (location.protocol === 'http:') status('copy-status', '当前为明文 HTTP，请只在可信网络使用。');
  $('invite-title').focus();
}

async function copy(value, message) {
  if (!value) return;
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(value);
    else {
      const temp = node('textarea', 'sr-only');
      temp.value = value;
      document.body.append(temp);
      try {
        temp.select();
        if (!document.execCommand('copy')) throw new Error();
      } finally { temp.remove(); }
    }
    status('copy-status', message, true);
  } catch { status('copy-status', '浏览器未允许复制，请手动选中并复制。'); }
}

$('copy-invite').onclick = () => copy($('invite-text').textContent, '已复制登录说明，里面没有密码。');
$('copy-password').onclick = () => copy($('invite-password').value, '已复制初始密码，请单独私下发送。');
$('reveal-password').onclick = () => {
  const visible = $('invite-password').type === 'text';
  $('invite-password').type = visible ? 'password' : 'text';
  $('reveal-password').textContent = visible ? '显示' : '隐藏';
};
$('dismiss-invite').onclick = dismiss;

function memberLimits(prefix) {
  return { daily_limit: Number($(prefix + '-quota').value || 0), expires_on: $(prefix + '-expires').value };
}

submit('member-form', 'member-status', async (generation) => {
  const account = await api('/api/admin/members', { action: 'create', username: $('member-username').value, ...memberLimits('member') });
  if (generation !== revision) return;
  $('member-form').reset();
  status('member-status', '已创建 ' + account.username + '。', true);
  invite(account);
  $('member-search').value = '';
  page = 1;
  await loadMembers();
});

function edit(member, action) {
  editMember = { record: member.id, action };
  const labels = { password: '重置密码', limits: '期限与额度', disable: '停用账号', enable: '启用账号' };
  const hints = {
    password: '将生成新的初始密码，旧登录随即失效。请单独交给成员。',
    limits: '到期日当天可用。按北京时间计算，每天零点重置次数。',
    disable: '停用后将立即退出该成员的登录，之后可重新启用。', enable: '重新启用后，成员仍需在有效期内登录。',
  };
  $('member-edit-title').textContent = labels[action] + ' · ' + member.username;
  $('member-edit-hint').textContent = hints[action];
  $('edit-limits').hidden = action !== 'limits';
  $('edit-quota').value = member.daily_limit;
  $('edit-expires').value = member.expires_on;
  $('edit-submit').textContent = action === 'limits' ? '保存' : '确认' + labels[action];
  status('edit-status');
  $('member-dialog').showModal();
}

submit('member-edit-form', 'edit-status', async (generation) => {
  const request = { ...editMember };
  if (request.action === 'limits') Object.assign(request, memberLimits('edit'));
  const account = await api('/api/admin/members', request);
  if (generation !== revision) return;
  $('member-dialog').close();
  if (account.initial_password) invite(account);
  if (request.action === 'disable' && $('invite-title').textContent === account.username + ' 的登录说明') dismiss();
  await loadMembers();
});

async function loadMembers() {
  const generation = ++memberRevision;
  const query = $('member-search').value.trim();
  try {
    const result = await api('/api/admin/members?page=' + page + '&q=' + encodeURIComponent(query));
    if (generation !== memberRevision) return;
    $('members-title').textContent = '成员列表 · ' + result.total;
    $('members').replaceChildren(...result.members.map((member) => {
      const row = node('li', 'task member');
      const details = node('div', 'task-info');
      const head = node('div', 'actions');
      const current = !member.enabled ? '已停用' : member.expired ? '已到期' : member.setup_required ? '待改密' : '已启用';
      head.append(node('strong', 'task-name', member.username), node('span', 'badge' + (current === '已启用' ? '' : ' muted-badge'), current));
      const limit = member.daily_limit ? member.used_today + ' / ' + member.daily_limit + ' 次' : member.used_today + ' 次，不限额';
      details.append(head, node('span', 'task-meta', (member.expires_on ? '有效至 ' + member.expires_on : '长期有效') + ' · 今天已用 ' + limit));
      const actions = node('div', 'actions');
      actions.append(button('期限与额度', () => edit(member, 'limits')), button('重置密码', () => edit(member, 'password')),
        button(member.enabled ? '停用' : '启用', () => edit(member, member.enabled ? 'disable' : 'enable'), 'plain'));
      row.append(details, actions);
      return row;
    }));
    status('members-notice', result.members.length ? '' : query ? '没有匹配的成员，请换个名字搜索。' : '还没有成员，创建后会显示在这里。');
    $('pages').hidden = result.pages <= 1;
    $('members-page').textContent = '第 ' + result.page + ' / ' + Math.max(1, result.pages) + ' 页';
    $('members-prev').disabled = result.page <= 1;
    $('members-next').disabled = result.page >= result.pages;
  } catch (e) { if (generation === memberRevision) failed('members-notice', e); }
}

async function loadService() {
  const generation = revision;
  status('service-status', '正在读取…');
  try {
    const result = await api('/api/admin/status');
    if (generation !== revision) return;
    status('service-status', '应用和账号服务在线 · 应用启动于 ' + stamp(result.started), true);
    const metric = (label, value) => {
      const box = node('div', 'metric');
      box.append(node('span', 'muted', label), node('strong', '', value));
      return box;
    };
    $('metrics').replaceChildren(metric('正在处理', result.running + ' / 2 项'), metric('临时文件', bytes(result.cached)),
      metric('缓存磁盘可用空间', bytes(result.free) + ' / ' + bytes(result.total)));
    const cert = result.certificate;
    const labels = { pending: '等待首次检查', off: '当前使用 HTTP', ok: '检查正常', error: '检查失败', expiring: '即将到期' };
    const info = $('certificate');
    info.replaceChildren(node('strong', cert.status === 'error' || cert.status === 'expiring' ? 'warning' : 'ok', labels[cert.status] || '等待检查'));
    const detail = (text) => info.append(node('p', 'help muted', text));
    if (cert.manager) detail('续期管理 · ' + cert.manager);
    if (cert.issuer) detail((cert.last_known ? '上次记录的签发机构' : '签发机构') + ' · ' + cert.issuer);
    if (cert.expires_at) detail(stamp(cert.expires_at) + ' 到期 · 约剩 ' + cert.days + ' 天');
    if (cert.checked) detail('最近检查 · ' + stamp(cert.checked));
    if (cert.checked && Date.now() / 1000 - cert.checked > 7200) detail('检查记录超过两小时，请在服务器运行 mediadock cert-check 更新。');
    if (cert.advice) detail(cert.advice);
    detail(cert.notification_failed ? '上次通知未能发出，请检查邮件配置。' : result.notifications ? '已配置提醒邮箱' : '尚未配置邮件提醒');
    $('restore-config').textContent = result.can_restore ? '网址改错了？在服务器执行 mediadock restore 仅恢复上次访问设置，保留账号。' : '暂时没有可回退的访问配置。';
    $('backups').replaceChildren(...result.backups.map((item) => {
      const row = node('li', 'backup');
      row.append(node('strong', '', stamp(item.time) + ' · ' + bytes(item.size)), node('span', 'task-meta', item.name));
      return row;
    }));
    if (!result.backups.length) $('backups').append(node('li', 'help muted', '暂无本机备份记录。'));
  } catch (e) { if (generation === revision) failed('service-status', e); }
}

$('edit-cancel').onclick = () => $('member-dialog').close();
$('member-search').oninput = () => { page = 1; memberRevision++; clearTimeout(searching); searching = setTimeout(loadMembers, 260); };
$('members-refresh').onclick = loadMembers;
$('members-prev').onclick = () => { if (page > 1) { page--; loadMembers(); } };
$('members-next').onclick = () => { page++; loadMembers(); };
$('members-tab').onclick = () => tab(false);
$('service-tab').onclick = () => tab(true);
$('service-refresh').onclick = loadService;
function usage(info) {
  const text = ['粘贴链接，预览可用格式，或直接开始下载。'];
  if (info.daily_limit) text.push('今天已用 ' + info.used_today + ' / ' + info.daily_limit + ' 次，北京时间零点重置。');
  if (info.expires_on) text.push('账号有效至 ' + info.expires_on + '（北京时间）。');
  $('workspace-hint').textContent = text.join(' ');
}

async function identify() {
  const attempt = ++linksRevision;
  const text = $('url').value.trim();
  const found = await api('/api/links', { text });
  if (attempt !== linksRevision || text !== $('url').value.trim()) return false;
  parsedText = text;
  choices = found.links;
  $('platforms').textContent = '可尝试 ' + found.platforms.join('、') + ' 的公开作品。';
  $('link-select').replaceChildren(new Option('请选择要处理的作品', ''), ...choices.map((item, i) =>
    new Option(item.platform + ' · ' + item.url.slice(0, 90), String(i))));
  $('link-choice').hidden = choices.length < 2;
  status('recognized', !text ? '' : choices.length > 1 ? '识别到 ' + choices.length + ' 个作品链接。' :
    choices.length ? '已识别 · ' + choices[0].platform : '未找到支持的 HTTPS 链接，请检查分享内容。', Boolean(choices.length));
  return true;
}

$('url').oninput = () => {
  linksRevision++;
  parsedText = selectedJob = null;
  choices = [];
  $('link-choice').hidden = true;
  status('job-status');
  status('recognized');
  clearTimeout(typing);
  const current = revision;
  typing = setTimeout(() => identify().catch((e) => { if (current === revision) failed('recognized', e); }), 320);
};
$('clear-link').onclick = () => { $('url').value = ''; $('url').oninput(); $('url').focus(); };

async function start(preview, source = null, quality = $('quality').value, output = $('output').value) {
  const generation = revision;
  if (!user || user.role === 'admin' || user.setup_required) return;
  clearTimeout(typing);
  if (!source && !$('url').value.trim()) { $('url').reportValidity(); return; }
  $('preview').disabled = $('download').disabled = true;
  selectedJob = null;
  status('job-status');
  try {
    const request = { quality, output, preview };
    if (source) request.source = source;
    else {
      if (parsedText !== $('url').value.trim() && !await identify()) return;
      if (!choices.length) throw new Error('请粘贴支持平台的 HTTPS 作品链接。');
      if (choices.length > 1 && !$('link-select').value) {
        $('link-select').focus();
        throw new Error('请选择一个作品再继续。');
      }
      request.url = choices[Number($('link-select').value || 0)].url;
    }
    const job = await api('/api/jobs', request);
    if (generation !== revision) return;
    selectedJob = job.id;
    await refresh();
  } catch (e) { if (generation === revision) failed('job-status', e); }
  finally { $('download').disabled = $('preview').disabled = false; }
}

$('job-form').onsubmit = (event) => { event.preventDefault(); start(false); };
$('preview').onclick = () => start(true);

async function cancelJob(id) {
  const generation = revision;
  try {
    await api('/api/jobs/' + id + '/cancel', {});
    if (generation === revision) await refresh();
  } catch (e) { if (generation === revision) failed('jobs-notice', e); }
}

function previewOptions(job, container) {
  const select = node('select');
  select.setAttribute('aria-label', '预览可用格式与预计大小');
  const selected = $('option-' + job.id)?.value;
  select.id = 'option-' + job.id;
  const options = job.choices;
  options.forEach((row, i) => {
    const facts = [row.format.toUpperCase()];
    if (row.height) facts.push(row.height + 'p');
    if (row.merge) facts.push('自动合并');
    facts.push(row.size ? (row.estimated ? '约 ' : '') + bytes(row.size) : '大小未知');
    if (row.size > 128 * 2 ** 20) facts.push('超出上限');
    const option = new Option(facts.join(' · '), String(i));
    option.disabled = row.size > 128 * 2 ** 20;
    select.add(option);
  });
  if (selected !== undefined) select.value = selected;
  if (!select.selectedOptions.length || select.selectedOptions[0].disabled) select.selectedIndex = options.findIndex((row) => row.size <= 128 * 2 ** 20);
  const save = button('下载此格式', () => {
    const item = options[Number(select.value)];
    const quality = item.height ? String(item.height) : 'auto';
    start(false, job.id, quality, item.format);
  }, 'primary');
  save.disabled = options.every((row) => row.size > 128 * 2 ** 20);
  if (save.disabled) {
    select.selectedIndex = 0;
    container.append(node('span', 'task-meta warning', '可选格式均超过 128 MiB，请换一个较短的作品。'));
  }
  container.append(select, save);
}

function countdown() {
  for (const el of document.querySelectorAll('[data-until]')) {
    const remaining = Math.max(0, Math.floor((Number(el.dataset.until) - Date.now()) / 1000));
    el.textContent = remaining > 0 ? '预计 ' + timeLeft(remaining) + ' 后清理' : '已到清理时间，请刷新';
    el.classList.toggle('warning', remaining < 180);
  }
}

function draw(jobs) {
  const active = document.activeElement;
  const focus = active?.closest('[data-action]')?.dataset.action;
  const rows = jobs.map((job) => {
    const item = node('li', 'task job');
    const info = node('div', 'task-info');
    const actions = node('div', 'actions');
    const facts = [job.platform, stamp(job.created)];
    if (job.author) facts.push(job.author);
    if (job.duration) facts.push(timeLeft(job.duration));
    if (job.pictures) facts.push(job.pictures + ' 张');
    if (job.height) facts.push(job.height + 'p');
    if (job.cover && job.status === 'preview') {
      const image = node('img', 'cover');
      image.src = '/api/jobs/' + job.id + '/cover';
      image.alt = '作品封面';
      image.onerror = () => image.remove();
      item.append(image);
    }
    const names = { preview: '可选格式', ready: '已完成', running: job.phase, failed: '处理失败', cancelled: '已取消' };
    info.append(node('strong', 'task-name', job.title || job.platform + (job.preview ? ' 作品预览' : ' 下载任务')));
    if (job.status === 'ready') facts.push(bytes(job.size));
    info.append(node('span', 'task-meta', facts.join(' · ')));
    if (job.id === selectedJob) {
      status('job-status', job.status === 'running' ? '正在处理，请在下方查看进度。' :
        job.status === 'failed' ? job.error : job.status === 'cancelled' ? '任务已取消，可重新尝试。' :
          job.status === 'preview' ? '预览已就绪，请在下方选择格式。' : '文件已就绪，请及时保存。', job.status !== 'failed');
    }
    if (job.status === 'running') {
      const progress = node('progress');
      const line = [job.phase];
      if (job.received) line.push(bytes(job.received));
      if (job.total) {
        progress.max = job.total;
        progress.value = Math.min(job.received || 0, job.total);
        line.push('共约 ' + bytes(job.total) + '（' + Math.floor(100 * progress.value / progress.max) + '%）');
      }
      if (job.eta > 0 && job.phase !== '正在合并音视频') line.push('还需约 ' + timeLeft(job.eta));
      progress.setAttribute('aria-label', line.join(' · '));
      info.append(progress, node('span', 'task-meta', line.join(' · ')));
      if (!['正在取消', '确认下载额度'].includes(job.phase)) actions.append(button('取消', () => cancelJob(job.id)));
    } else if (job.status === 'preview') {
      previewOptions(job, actions);
    } else if (job.status === 'ready') {
      const life = node('span', 'task-meta');
      life.dataset.until = String(Date.now() + job.remaining * 1000);
      info.append(life);
      const download = node('a', 'download', '保存 ' + job.format.toUpperCase());
      download.href = '/api/jobs/' + job.id + '/file';
      download.download = '';
      actions.append(download);
    } else {
      info.append(node('span', 'task-meta warning', job.error || names[job.status]));
      actions.append(button('重新尝试', () => start(job.preview, job.id, job.quality, job.output)));
      if (!job.preview && job.output !== 'zip') actions.append(button('换画质', () => start(true, job.id, 'auto', 'auto')));
    }
    [...actions.children].forEach((child, index) => { child.dataset.action = job.id + '-' + index; });
    item.append(info, actions);
    return item;
  });
  $('jobs').replaceChildren(...rows);
  if (selectedJob && !jobs.some((job) => job.id === selectedJob)) {
    selectedJob = null;
    status('job-status', '上一个任务已清理，可重新提交。');
  }
  if (focus) (document.querySelector('[data-action="' + focus + '"]') || $('refresh')).focus({ preventScroll: true });
  countdown();
}

async function refresh() {
  clearTimeout(polling);
  if (!user || user.role === 'admin' || user.setup_required) return;
  const current = ++jobRevision;
  let delay = 4500;
  try {
    const { jobs, usage: limits } = await api('/api/jobs');
    if (current !== jobRevision) return;
    usage(limits || {});
    draw(jobs);
    status('jobs-notice', jobs.length ? '' : '还没有任务。预览和下载进度都会显示在这里。');
    delay = jobs.some((job) => job.status === 'running') ? 1400 : 15000;
  } catch (error) { if (current === jobRevision) failed('jobs-notice', error); }
  finally { if (current === jobRevision) polling = setTimeout(refresh, delay); }
}

$('account-button').onclick = () => {
  const open = $('settings').hidden;
  settings(open);
  if (open) $('current-password').focus();
};
$('logout').onclick = async () => {
  $('logout').disabled = true;
  const generation = revision;
  try {
    await api('/api/logout', {});
    if (generation === revision) show(null, '已退出登录。', true);
  } catch (e) { if (generation === revision) failed('notice', e); }
  finally { $('logout').disabled = false; }
};
$('refresh').onclick = refresh;
$('retry').onclick = connect;
setInterval(countdown, 1000);
window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
connect();
