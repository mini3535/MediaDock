/// <reference path="../pb_data/types.d.ts" />
migrate((app) => {
  const members = new Collection({
    type: 'auth',
    name: 'members',
    listRule: null,
    viewRule: null,
    createRule: null,
    updateRule: null,
    deleteRule: null,
    manageRule: null,
    authRule: 'enabled = true',
    passwordAuth: { enabled: true, identityFields: ['username'] },
    authAlert: { enabled: false },
    oauth2: { enabled: false },
    otp: { enabled: false },
    mfa: { enabled: false },
    authToken: { duration: 28800 },
    fields: [
      { name: 'username', type: 'text', required: true, min: 3, max: 32, pattern: '^[a-z0-9][a-z0-9_.-]{2,31}$' },
      { name: 'enabled', type: 'bool' },
    ],
    indexes: ['CREATE UNIQUE INDEX idx_mediadock_members_username ON members (username)'],
  });
  app.save(members);
  const password = members.fields.getByName('password');
  members.fields.getByName('email').required = false;
  password.min = 12;
  password.max = 64;
  app.save(members);
}, (app) => app.delete(app.findCollectionByNameOrId('members')));
