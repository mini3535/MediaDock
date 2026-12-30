// Invalidate existing sessions immediately on disable or re-enable.
onRecordUpdate((e) => {
  if (e.record.getBool('enabled') !== e.record.original().getBool('enabled')) {
    e.record.refreshTokenKey();
  }
  e.next();
}, 'members');

// The browser never receives a PocketBase token. Only the app calls this route.
routerAdd('POST', '/api/mediadock/password', (e) => {
  const body = new DynamicModel({ current: '', next: '' });
  e.bindBody(body);
  if (body.next.length < 12 || body.next.length > 64 ||
      body.current === body.next || body.current.length > 64) {
    throw new BadRequestError('Invalid password');
  }
  e.app.runInTransaction((tx) => {
    const record = tx.findRecordById('members', e.auth.id);
    if (!record.getBool('enabled') || record.tokenKey() !== e.auth.tokenKey() ||
        !record.validatePassword(body.current)) {
      throw new BadRequestError('Invalid password');
    }
    record.setPassword(body.next);
    tx.save(record);
  });
  return e.json(200, { success: true });
}, $apis.requireAuth('members'));

// Require the current password even when authenticated as a superuser.
// Both changes are atomic and changing the password revokes old tokens.
routerAdd('POST', '/api/mediadock/admin/profile', (e) => {
  const body = new DynamicModel({ current: '', next: '', email: '' });
  e.bindBody(body);
  const bytes = unescape(encodeURIComponent(body.next)).length;
  if (Array.from(body.next).length < 12 || bytes > 64 || !body.next.trim() ||
      body.current === body.next || body.current.length > 64 ||
      !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(body.email) || body.email.length > 254) {
    throw new BadRequestError('Invalid account details');
  }
  e.app.runInTransaction((tx) => {
    const record = tx.findRecordById('_superusers', e.auth.id);
    if (record.tokenKey() !== e.auth.tokenKey() || !record.validatePassword(body.current) ||
        (record.getBool('mediadockSetupRequired') && record.email() === body.email)) {
      throw new BadRequestError('Invalid account details');
    }
    record.setEmail(body.email);
    record.setPassword(body.next);
    record.set('mediadockSetupRequired', false);
    tx.save(record);
  });
  // The generated password is no longer valid. Remove its recovery copy.
  try { $os.remove(e.app.dataDir() + '/mediadock-initial-admin.json'); } catch (_) {}
  return e.json(200, { success: true });
}, $apis.requireAuth('_superusers'));
