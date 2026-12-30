migrate((app) => {
  const collection = app.findCollectionByNameOrId('_superusers');
  collection.fields.add(new BoolField({ name: 'mediadockSetupRequired' }));
  app.save(collection);
}, (app) => {
  const collection = app.findCollectionByNameOrId('_superusers');
  collection.fields.removeByName('mediadockSetupRequired');
  app.save(collection);
});
