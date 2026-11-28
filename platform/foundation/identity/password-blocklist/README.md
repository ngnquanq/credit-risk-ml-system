# Password blocklist

`common-passwords.txt` is the list of passwords Keycloak refuses (policy `passwordBlacklist(common-passwords.txt)` in both
realms). NIST SP 800-63B-4 asks verifiers to compare a new password against a list of commonly used and breached
passwords.

| | |
|---|---|
| Source | SecLists, `Passwords/Common-Credentials/Pwdb_top-10000.txt` (the 10,000 most frequent passwords of the pwdb corpus) |
| Repository | https://github.com/danielmiessler/SecLists |
| Commit | `12274c98fdebe98c7a7284914436a472ed469aed` (last commit that changed this file) |
| Download | `https://raw.githubusercontent.com/danielmiessler/SecLists/12274c98fdebe98c7a7284914436a472ed469aed/Passwords/Common-Credentials/Pwdb_top-10000.txt` |
| Licence | MIT (Copyright (c) 2018 Daniel Miessler) |
| SHA-256 | `d9a018818f2357ac34c0534bdfd67826811859ae858bfd6398559085c7f4e925` |
| Size | 10,000 lines, 80,456 bytes, UTF-8, unmodified |

Check it: `shasum -a 256 platform/foundation/identity/password-blocklist/common-passwords.txt`.

How it reaches Keycloak: `make k8s-identity` puts the file into ConfigMap `keycloak-password-blocklist` (key
`common-passwords.txt`), mounted read-only at `/opt/keycloak/data/password-blacklists/`, the directory Keycloak reads
blocklists from by default. Realm files are only imported when a realm does not exist yet, so a running cluster gets the new
policy from `scripts/ops/apply_password_policy.sh`.

Limits, stated plainly:

- Only 118 of the 10,000 entries are 12 characters or longer, so against the 15-character minimum for customers the list
  rarely matches. It still blocks the most common passwords for staff (minimum 12) and is the mechanism the standard asks for.
- A larger breached-password list would be better. A ConfigMap is limited to 1 MiB (and `kubectl apply` stores the content
  twice), so a list of 100,000 or more needs a different delivery, such as an init container that downloads a pinned file.
- The list is public, so a match tells an attacker nothing new; it is not a secret.
