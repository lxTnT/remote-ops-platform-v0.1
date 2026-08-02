# P2-003B local Guacamole 1.6.0 extension POC

This directory is a throwaway, source-backed POC. It is **not** a production
Guacamole extension and must not be copied into a company deployment or an
offline delivery ZIP.

The POC answers three narrow questions:

1. Can a Guacamole 1.6.0 `AuthenticationProvider` read a controlled short
   claim and expose exactly one mapped connection? Yes, when the claim is
   already authenticated and carried in `Credentials`.
2. Can a 1.6.0 `Listener` obtain a tunnel UUID and the claim fields? Yes for
   `GuacamoleTunnel.getUUID()` and `Credentials`; the public event does not
   expose the connection identifier directly.
3. Does the public close event carry a disconnect reason or a durable outbox?
   No. The POC accepts an optional caller-supplied parameter only to make this
   gap executable; retries, authentication, and deduplication remain an
   external sink/Gateway responsibility.

Run the test in one command from this directory (Docker provides the JDK and
Maven so the host does not need a Java installation):

```powershell
docker run --rm --mount "type=bind,source=$((Get-Location).Path),target=/workspace" -w /workspace maven:3.9-eclipse-temurin-17 mvn -B -q test
```

The manifest is only a 1.6.0 compatibility declaration. No JAR is packaged or
installed by this POC.
