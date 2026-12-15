# Farside tabs extension

`manifest.json` is a Firefox WebExtension with a fixed ID,
`tabs@farside.local`. It requests `tabs`, `history`, `bookmarks`, and
`nativeMessaging`; the browser APIs are read-only. Its background script sends
bounded tab state plus the latest 30 history records and up to 50 recently added URL bookmarks through the
`farside_tabs` native-messaging host. The host manifest must be installed in a
Firefox native-messaging host search path and its `path` must point to an
executable installation of `host.py`.

Firefox Release and Beta require the extension XPI to be Mozilla signed. A
test installation can use a signed development artifact. Do not set or toggle
`xpinstall.signatures.required`; production signing and Firefox's normal
signature enforcement remain in effect.

The worker suppresses library contents for private-mode sessions and clears
the in-memory snapshot when the lease ends. Library reads are owner-authenticated,
marked `Cache-Control: no-store`, and are not cached by the service worker.
The host sends accepted snapshots to `$HOME/.fs/t`, a Unix datagram socket
owned and bound by the session worker. It never creates that path or writes a
file. The worker must install the host under the browser user's environment
and perform the socket peer credential check.
