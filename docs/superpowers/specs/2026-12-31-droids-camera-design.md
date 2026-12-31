# What the humanoid sees, on the droids display

Status: approved by the owner and built on 2026-12-31 (droids/). No private details in this file: the repository is public.

**Why.** Whoever opens the droids display wants to see what the humanoid sees while it is on.

**Goals.** A picture about once a second, on the local page and on the encrypted remote page, with its age. Click it to swap: large picture,
small robot.
**Not goals.** Video, sound, recording, recognizing people, moving anything.
**It fails if** an old picture passes for a live one, if it gets in the way of a greeting or a talk, or if a picture stays behind when nobody looks.

## Approaches
A. Snapshots, one a second: fits the page, which already refreshes once a second. B. Real video: smoother, but needs a streaming server of its
own and a way through to the web host. C. The robot's existing private viewer in a frame: works only at home, and holds the camera for itself.
A was recommended and chosen, for both pages.

## Design (A)
- **On the robot:** a program of its own that can only take pictures: no microphone, speaker or movement code. It answers each `?` with one
  picture of 960 × 540, or says why there is none. It ends when nobody asks.
- **Greetings and talks come first.** The program never takes the camera lock. It looks whether somebody holds it, and then takes no picture.
- **When:** only while somebody has the page open and the robot is live. Nothing is written to disk on the robot or the Mac.
- **Fresh or nothing:** a picture that is the same as the one before, or older than a few seconds, is not shown. One that fails (about 1 in 25) leaves the last one until then. The page says "No fresh
  picture" or that the camera is in use.
- **Remote:** a file of its own, encrypted on the Mac with the same key as the snapshot. It is there only for a viewer of the remote page, and is removed when nobody watches, when the robot is
  off, when the service stops and when the connection closes.
- **Known and accepted by the owner:** all displays share one key, so who can open one of them can see these pictures.

## Left to the builder
Names, sizes on the page, how the phone layout shows it, tests with made-up pictures. README and config.example.yaml change too.
