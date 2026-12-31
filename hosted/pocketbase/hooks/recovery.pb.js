// This command requires local access to the private database. It adds no HTTP route.
$app.rootCmd.addCommand(new Command({
  use: 'mediadock-reset-admin <request-file>',
  short: 'Reset an existing MediaDock administrator from the server terminal',
  run: (cmd, args) => {
    if (args.length !== 1) throw new Error('Expected a private request file');
    const data = JSON.parse(toString($os.readFile(args[0])));
    $os.remove(args[0]);
    if (typeof data.id !== 'string' || typeof data.email !== 'string' ||
        typeof data.password !== 'string' || Array.from(data.password).length < 12 ||
        unescape(encodeURIComponent(data.password)).length > 64 || !data.password.trim()) {
      throw new Error('Invalid reset request');
    }
    if (!$app.isBootstrapped()) $app.bootstrap();
    $app.runInTransaction((tx) => {
      const record = tx.findRecordById('_superusers', data.id);
      if (record.email() !== data.email) throw new Error('Administrator changed, select it again');
      record.setPassword(data.password);
      // Revoke existing tokens even if the chosen password happens to match.
      record.refreshTokenKey();
      tx.save(record);
    });
  },
}));
