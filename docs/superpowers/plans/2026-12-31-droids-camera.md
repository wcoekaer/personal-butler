# What the humanoid sees: implementation plan

> **For agentic workers:** carried out natively in one session (superpowers:executing-plans). The owner approved building, installing and publishing.

**Goal:** a picture a second from the humanoid's head camera on the droids display, local and remote, only while somebody looks and the robot is on.

**Architecture:** a camera-only program on the robot answers `?` with a small JPEG. `droids/service.py` asks it over SSH, keeps one picture in
memory, serves it as `/sight.jpg` and uploads it encrypted as `sight.enc` through the open connection. `page.html` shows it over the 3D view.

**Tech stack:** C++17 with the vendor's SDK and libjpeg; Python with aiohttp; plain JavaScript.

**Spec:** `docs/superpowers/specs/2026-12-31-droids-camera-design.md`

## Global constraints
- 960 × 540, one a second. Nothing on disk on the robot or the Mac. No microphone, speaker or movement code.
- The program never takes the camera lock; it only looks whether somebody holds it.
- A picture that repeats, or is older than 5 seconds, is not shown.
- `page.html` is public: no names, addresses or keys. US English. Work in a copy: the live service publishes the page when the file changes.

## Review focus (each has a test)
1. The vendor's video service repeats one picture: the page must say so, not show it as live.
2. The connection to the web host drops with a picture on it: the other end removes it.
3. The upload stream stays in step when a picture and a snapshot follow each other.
4. The picture is asked for without the token: refused.
5. The page's own data stops coming while a picture is up: the picture goes away.

### Task 1: the program on the robot
**Files:** `R1/cloud/r1_eye.cpp`, `R1/cloud/build-eye.sh` (robot repository, beside the reader).
**Produces:** for each `?` one line `{"v":1,"size":N}` and N bytes of JPEG, or `{"v":1,"size":0,"why":"busy"|"none"}`. Ends after 30 s without a question.
- [x] Build on the robot's computer in a folder of its own. Check: 5 pictures of 960 × 540, all different; `busy` while a lock is held; ends by itself
  when input closes; no microphone, speaker or motion symbol in the program.
- [x] Install beside the reader.

### Task 2: the service
**Files:** `droids/service.py`, `tests/test_droids.py`, `config.example.yaml`, `README.md`.
**Produces:** `Eye(cfg, clock)` with `take(head, picture, at)`, `now() -> Optional[bytes]`, `drop()`, `status() -> Optional[dict]` (`state` is `ok`, `wait`, `busy`
or `none`; `at` with `ok`), `run(wanted)`; `Board.eye`; `r1.sight` in the snapshot; `Stream.show(picture)`; `GET /sight.jpg`. Setting: `droids.r1.camera`.
- [x] Tests first: a picture is live and then old; the same picture twice does not renew it; `busy` drops it; bad sizes and other data are refused; `sight` is
  absent without the setting; the session ends when nobody looks; the upload loop writes, removes, and removes on close; `/sight.jpg` needs the token.
- [x] Implement; all droids tests pass.

### Task 3: the page
**Files:** `droids/page.html`.
**Consumes:** `r1.sight`, `sight.jpg`, `sight.enc`.
- [x] Shown only while the robot is live. Click swaps it with the 3D view; on phones it stands full width under it. Texts: "Looking…", "No fresh picture",
  "Camera in use". Gone when the page's data is older than 8 seconds.
- [x] Check in a real browser with a made-up picture: desktop, swapped, phone, busy, frozen, off, and the encrypted remote path.

### Task 4: live
- [x] Compare the live files with the ones copied at the start, install, set `droids.r1.camera`, restart the droids display.
- [x] Check live, by numbers only: pictures arrive locally and decrypt from the web copy, and `sight.enc` goes when the connection drops.
- [ ] Check live that `sight.enc` goes after the last viewer leaves. So far only seen in the test setup: somebody had the page open during the live check.
