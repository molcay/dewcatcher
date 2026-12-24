# Security

Please don't report security problems in a public issue. Use **Report a vulnerability** on the Security tab of this repository instead, so it can be fixed before others learn about it.

Say which version you use, what an attacker could do, and how to reproduce it. Don't include real passwords, cookies or tokens.

Only the latest version gets fixes.

Dewcatcher starts containers through a restricted Docker proxy, and keeps the logins of your stores in `data/`. Anyone who can use Docker on the server, or read that folder, can get at them. That's expected, and not a vulnerability by itself.
