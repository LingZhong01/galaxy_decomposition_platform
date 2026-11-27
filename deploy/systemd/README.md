# Persistent local services

These user-level systemd units keep the platform independent from a VS Code or
SSH terminal lifecycle. They intentionally reference the checked-out source
trees and the persistent data directories under `/mnt/data`.

Install and start:

```bash
systemctl --user link "$PWD"/deploy/systemd/galaxy-{communication,chat,platform}.service
systemctl --user daemon-reload
systemctl --user enable --now galaxy-communication.service galaxy-chat.service galaxy-platform.service
```

Inspect:

```bash
systemctl --user status galaxy-communication.service galaxy-chat.service galaxy-platform.service
journalctl --user -u galaxy-communication.service -f
```

For the services to survive the final interactive login session and start at
boot, enable lingering once with `loginctl enable-linger "$USER"`.
