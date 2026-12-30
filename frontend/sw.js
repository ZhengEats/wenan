/* 问安 Service Worker：仅用于系统通知（到点提醒走通知栏）。
   页面轮询 /api/reminders/due，到点后经本 SW 调 showNotification。 */
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(clients.matchAll({ type: 'window', includeUncontrolled: true }).then(cs => {
    for (const c of cs) { if ('focus' in c) return c.focus(); }
    return clients.openWindow('/');
  }));
});
