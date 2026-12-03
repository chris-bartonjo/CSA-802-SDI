// Service worker. Shows system notifications when the page is in the background and focuses the app on click.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window' }).then(list =>
    list.length ? list[0].focus() : self.clients.openWindow('/?view=alerts')));
});
// Push from a push service (Web Push or Firebase Cloud Messaging) would arrive here in production.
self.addEventListener('push', e => {
  const d = e.data ? e.data.json() : { title: 'School Events', body: 'New update' };
  e.waitUntil(self.registration.showNotification(d.title, { body: d.body, icon: 'icon.svg' }));
});
