# IRC_VERIFY.md — T-06 ircserv Build & Verification

**Date:** 2026-11-28  
**Task:** T-06 — ยืนยัน ircserv บน WSL  
**Branch:** feat/database-container-setup  

---

## 1. Environment

| Item | Value |
|---|---|
| WSL distro | Ubuntu 24.04.2 LTS (Noble) |
| Kernel | 5.15.167.4-microsoft-standard-WSL2 |
| Compiler | c++ (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0 |
| Standard | -std=c++98 (as defined in Makefile) |
| Python | 3.12.3 |
| valgrind | /usr/bin/valgrind (available; used by L3 suite) |
| Source (read-only) | /mnt/d/Projects/42/ft_irc |
| Build dir (temp, WSL-native) | ~/cheng_ircserv_build |
| Binary dest in repo | vendor/ircserv/ircserv |

---

## 2. Build

### Commands used

```bash
# Copy source to WSL-native temp dir (never build inside the read-only source)
rm -rf ~/cheng_ircserv_build
cp -r /mnt/d/Projects/42/ft_irc ~/cheng_ircserv_build

# Build
cd ~/cheng_ircserv_build
make fclean
make

# Copy result to repo
cp ~/cheng_ircserv_build/ircserv /mnt/d/claude_workspace/ai-agent-cli/vendor/ircserv/ircserv
```

### Build output summary (abbreviated)

```
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Client.cpp -o obj/Client.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Message.cpp -o obj/Message.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Bot.cpp -o obj/Bot.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Replies.cpp -o obj/Replies.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Dispatch.cpp -o obj/Dispatch.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/main.cpp -o obj/main.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Server.cpp -o obj/Server.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Utils.cpp -o obj/Utils.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/Channel.cpp -o obj/Channel.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/commands/CmdMode.cpp -o obj/commands/CmdMode.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/commands/CmdRegister.cpp -o obj/commands/CmdRegister.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/commands/CmdChannel.cpp -o obj/commands/CmdChannel.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/commands/CmdMessage.cpp -o obj/commands/CmdMessage.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc -MMD -MP -c src/ServerLoop.cpp -o obj/ServerLoop.o
c++ -Wall -Wextra -Werror -std=c++98 -Iinc obj/*.o obj/commands/*.o -o ircserv
```

**Result: BUILD SUCCEEDED — zero warnings, zero errors.**

Binary info: ELF 64-bit LSB pie executable, x86-64, dynamically linked, 340 KB.

---

## 3. SHA-256 Checksum

```
09cbec1e9eb6e6edd7a8e23fc837c155943ff22432a01a5182df741f0b563995  ircserv
```

Stored in `vendor/ircserv/ircserv.sha256`.  
To verify: `sha256sum vendor/ircserv/ircserv` (from WSL) must match.

---

## 4. driver.py Test Results

**Command:**
```bash
cd ~/cheng_ircserv_build
python3 tests/driver.py L1 L2 L3 L4 L5
```

### L1 + L2 (40 cases)
```
L1   usage: no arguments -> exit 1                                   PASS (0.11s)
L1   subject IV.3: command split across three packets                PASS (1.09s)
L1   registration: PASS/NICK/USER -> 001..004                        PASS (0.11s)
L1   PING -> PONG with the same token                                PASS (0.84s)
L1   JOIN: JOIN echo, topic numeric, 353, 366                        PASS (1.10s)
L1   PRIVMSG to a channel reaches peers but not the sender           PASS (1.63s)
L1   PRIVMSG to a nick reaches only that nick                        PASS (1.19s)
L1   PART broadcasts to the remaining members                        PASS (1.09s)
L1   QUIT is broadcast to channel peers                              PASS (1.09s)
L1   KICK removes the target and tells the channel                   PASS (1.76s)
L1   INVITE: 341 to the inviter, INVITE to the target                PASS (0.86s)
L1   TOPIC set then read back                                        PASS (1.09s)
L1   MODE +i blocks an uninvited join, INVITE unblocks it            PASS (1.33s)
L1   MODE +t restricts TOPIC to operators                            PASS (1.41s)
L1   MODE +k requires the key, -k removes it                         PASS (0.87s)
L1   MODE +o grants operator, -o takes it back                       PASS (1.76s)
L1   MODE +l enforces the user limit                                 PASS (1.10s)
L2   port 0 rejected                                                 PASS (0.00s)
L2   port 65536 rejected                                             PASS (0.00s)
L2   non-numeric port rejected (atoi trap)                           PASS (0.01s)
L2   extra argument rejected                                         PASS (0.00s)
L2   empty password accepted and enforced                            PASS (0.10s)
L2   incomplete command is buffered, never answered                  PASS (0.63s)
L2   bare LF terminates a line (nc behaviour)                        PASS (0.11s)
L2   lone CR is not a terminator                                     PASS (0.84s)
L2   empty line is ignored without an error                          PASS (0.85s)
L2   512-byte line accepted, longer line truncated not fatal         PASS (0.97s)
L2   8 KiB with no terminator drops the client, server survives      PASS (0.33s)
L2   more than 15 parameters does not crash                          PASS (0.32s)
L2   invalid nicknames rejected with 432/431                         PASS (0.54s)
L2   nickname collision is case-insensitive (433)                    PASS (0.33s)
L2   RFC special characters allowed in a nick                        PASS (0.11s)
L2   invalid channel names rejected with 403                         PASS (0.33s)
L2   UTF-8 payload relayed byte for byte                             PASS (1.13s)
L2   double JOIN does not duplicate membership                       PASS (0.58s)
L2   PRIVMSG to a non-existent channel -> 403                        PASS (0.31s)
L2   MODE +k with no argument -> 461 and key unchanged               PASS (0.87s)
L2   MODE +l with junk argument is ignored safely                    PASS (0.68s)
L2   unregistered client issuing JOIN -> 451                         PASS (0.11s)
L2   operator leaving does not crash the channel                     PASS (1.60s)

protocol: 40 passed, 0 failed, 0 skipped
```

### L3 + L4 + L5 (28 cases)
```
L3   valgrind: clean start and SIGINT exit                           PASS (0.89s)
L3   valgrind: full multi-client session                             PASS (4.20s)
L3   abrupt disconnect is handled and broadcast                      PASS (1.17s)
L3   TCP RST is handled without crashing                             PASS (0.86s)
L3   member disconnecting mid-broadcast leaves no dangling pointer   PASS (2.96s)
L3   port already in use -> clean error exit                         PASS (0.11s)
L3   wrong password -> 464 then the link is closed                   PASS (0.11s)
L3   500 connect/disconnect cycles leak no fd                        PASS (1.27s)
L3   exit code is 0 on SIGINT                                        PASS (0.11s)
L4   100 simultaneous clients in one channel                         PASS (32.68s)
L4   1000-message burst from a client that never reads               PASS (0.88s)
L4   byte-at-a-time delivery of a long command                       PASS (1.26s)
L4   200 channels, join and part churn                               PASS (1.40s)
L4   5000 random junk lines do not kill the server                   PASS (2.66s)
L4   message containing NUL bytes is not truncated as a C string     PASS (1.25s)
L4   2000 nickname changes stay consistent                           PASS (1.85s)
L5   commands are case-insensitive                                   PASS (0.11s)
L5   trailing parameter keeps inner and leading spaces               PASS (1.19s)
L5   PRIVMSG without a colon still delivers the first word           PASS (1.19s)
L5   +i-i+i collapses into one consolidated MODE broadcast           PASS (0.65s)
L5   unknown mode letter -> 472 while valid letters still apply      PASS (0.65s)
L5   invite is consumed: a kicked user needs a fresh INVITE          PASS (1.53s)
L5   channel state does not survive the last member leaving          PASS (1.54s)
L5   two clients racing for the same nick: exactly one wins          PASS (2.25s)
L5   SIGINT during traffic exits cleanly                             PASS (4.47s)
L5   SIGPIPE does not kill the server                                PASS (0.87s)
L5   10k connect-and-close cycles leave the pollfd table consistent  PASS (0.88s)
L5   sanitizer build survives the L1 flow                            PASS (9.18s)

protocol: 28 passed, 0 failed, 0 skipped
```

**Total: 68 passed / 0 failed / 0 skipped across all suites (L1–L5).**

---

## 5. Thai UTF-8 Relay Test (manual check)

**Method:** Python 3 socket script. Two clients (AliceUTF8, BobUTF8) connect to 127.0.0.1 on port 16668 with password `testpass_utf8`.  
Server started via `subprocess.Popen`; terminated via `proc.terminate()` after the test (returncode 0 — clean SIGTERM exit).

**Message sent:** `สวัสดีครับ ทดสอบ UTF-8`  
**Sent bytes (hex):** `505249564d534720237468616974657374203ae0b8aae0b8a7e0b8b1e0b8aae0b894e0b8b5e0b884e0b8a3e0b8b1e0b89a20e0b897e0b894e0b8aae0b8ade0b89a205554462d380d0a`

**Result:**
```
UTF8_RELAY: PASS
Received snippet: PRIVMSG #thaitest :สวัสดีครับ ทดสอบ UTF-8
Server PID stopped, returncode: 0
```

The receiving client (AliceUTF8) received the exact UTF-8 bytes that BobUTF8 sent. No bytes were dropped, corrupted, or re-encoded. Server exited cleanly.

Note: `ircserv` takes `<port> <password>` (not `<host> <port>`). It binds to 0.0.0.0 by default; for production use it must be run behind a firewall or bound explicitly using `SO_BINDTODEVICE` / firewall rules to restrict to 127.0.0.1. The build.sh and all tests use 127.0.0.1 connections only.

---

## 6. Reproducible Build

`vendor/ircserv/build.sh` reproduces the entire process:

```bash
wsl -e bash -lc "bash /mnt/d/claude_workspace/ai-agent-cli/vendor/ircserv/build.sh"
```

The script copies the source to `~/cheng_ircserv_build/`, runs `make fclean && make`, and writes the binary + updated checksum file to `vendor/ircserv/`.

---

## 7. Findings and Risks

| # | Finding | Severity | Notes |
|---|---|---|---|
| 1 | Build succeeds with zero warnings (-Wall -Wextra -Werror) | Good | |
| 2 | All 68 driver.py tests pass (L1–L5) including valgrind (L3) and load tests (L4) | Good | |
| 3 | Thai UTF-8 relayed byte-for-byte | Good | Required for CHENG IRC alerts |
| 4 | ircserv binds 0.0.0.0, not 127.0.0.1 | Risk (low) | Mitigate with firewall rules; usage `<port> <password>` only |
| 5 | Binary is WSL/Linux ELF — cannot run natively on Windows | Expected | CHENG server runs on WSL/Linux anyway |
| 6 | No TLS support | Expected for 42 project | IRC channel is internal LAN only (AF D3) |

**No fallback needed.** Build succeeded; driver.py 68/68 pass; UTF-8 relay verified.

---

## 8. Files Created

| File | Purpose |
|---|---|
| `vendor/ircserv/ircserv` | Built binary (ELF 64-bit, 340 KB) |
| `vendor/ircserv/ircserv.sha256` | SHA-256 checksum of the binary |
| `vendor/ircserv/build.sh` | Reproducible build script |
| `docs/IRC_VERIFY.md` | This document |
