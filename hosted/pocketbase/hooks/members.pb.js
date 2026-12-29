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
