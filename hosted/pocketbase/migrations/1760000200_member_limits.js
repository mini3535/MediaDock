// Existing records keep their original password and start without limits.
migrate((app) => {
  const members = app.findCollectionByNameOrId('members');
  members.fields.add(new BoolField({ name: 'mustChange' }));
  for (const name of ['expiresOn', 'usageDay']) {
    members.fields.add(new TextField({ name, max: 10, pattern: '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' }));
  }
  for (const name of ['dailyLimit', 'usedToday']) {
    members.fields.add(new NumberField({ name, onlyInt: true, min: 0 }));
  }
  app.save(members);
}, (app) => {
  const members = app.findCollectionByNameOrId('members');
  for (const name of ['mustChange', 'expiresOn', 'usageDay', 'dailyLimit', 'usedToday']) {
    members.fields.removeByName(name);
  }
  app.save(members);
});
