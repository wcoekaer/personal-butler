# Get help here

Jarvis has a separate school and hospital workspace. On iPhone open **Get Help → Get help here**. Staff and shared-device users can open an institution link in a browser. On the public walkthrough, every institution, staff member and observation is fictional.

## Provision an institution

1. Enable the Jarvis mobile service. Configure its reachable hostname and port. For browser access, configure a matching, browser-trusted certificate chain and private key under `mobile.tls_certificate` and `mobile.tls_private_key` in the private configuration, then restart the service. iOS pins the leaf certificate when access is issued. Reissue native links after a certificate change. Keep existing household pairings in mind when changing that listener’s certificate.
2. Copy [the example directory](campus-directory.example.json) into an institution-controlled location. Use the institution’s real name, locally reviewed instructions, published service hours and time zones, accessibility arrangements, emergency and fallback numbers. The verifier is the accountable directory reviewer. Record `reviewed` and `valid_until` in Unix seconds. Enter `waiting_place` and `staffed_until` only after confirming a staffed waiting place and its expiry. Each service has a stable ID, an audience, a receiving team and either a queue or direct call. Set `drill` to `false` only for a directory approved for operation. Keep rosters and private directories out of source control.
3. Import the approved file and issue individual credentials from the Mac. The commands print a private access link and a revocation ID. Replace the example hostname, roles, teams and group with the institution’s assignments.

```sh
./jarvis campus-config /secure/path/institution.json
./jarvis campus-access harbor college "Student device" --host help.example.edu
./jarvis campus-access harbor teacher "Escorts desk operator" --team escort --host help.example.edu
./jarvis campus-access harbor teacher "Teacher on duty" --group class_b --host help.example.edu
./jarvis campus-access harbor teacher "Receiving nurse" --group class_b --host help.example.edu
./jarvis campus-access harbor teacher "Directory reviewer" --directory-editor --host help.example.edu
./jarvis campus-access harbor teacher "Emergency coordinator" --publisher --host help.example.edu
./jarvis campus-access harbor family "Caregiver device" --host help.example.edu
./jarvis campus-access harbor elementary "Office kiosk" --shared --host help.example.edu
./jarvis campus-revoke ACCESS_ID
```

Role IDs are `elementary`, `middle`, `high`, `college`, `teacher`, `hospital_staff`, `patient` and the caregiver role `family`. A personal staff credential can receive one or more explicitly assigned teams or class groups. Publishers can issue notices to selected roles within their institution. Credentials expire after 30 days by default, configurable with `--days` up to 90 days. The server stores a credential digest. Grant a distinct identity to each responder who needs to accept a request or confirm a handoff. A directory editor can review service hours, recipient names, fallback numbers, accessibility, approved instructions and time-limited staffed places in the web portal. Saving records the reviewer and expiry. A stale editor must reload before saving. Use the Mac import for initial setup, team assignments and rosters. A personal device’s offline copy is limited by its access expiry. Revoke a lost credential and use the institution’s device management for clearing an offline device.

## Operate a staffed queue

Open the staff portal and select **Go on duty**. Keep the queue in the foreground to renew its 45-second availability lease. Clients refresh about every five seconds. Requesters see service hours, last verification and a fallback number. An on-duty count means a responder has an active queue session. An individual request has its own sent, accepted and closed states. The accepting responder can reply, and the requester can see the responder’s name. A team member can take over after the owner’s access expires or is revoked. Users can make an urgent call directly. This deployment uses foreground polling; it needs an attended staff terminal and the institution’s existing emergency notification system for off-app reach.

## Role workflows

| Audience | Available workflows |
| --- | --- |
| Elementary students and families | Picture-led help, read-aloud choices, pickup desk and official reunification notices. Authorized school staff verify release in the school’s existing process. |
| Middle-school students | Private counselor request, alternate safeguarding contact, urgent help and staff replies. |
| High-school students | After-hours pickup, escort, confirmed staffed waiting place and direct access to the iPhone’s independent ride workflow. |
| College students | Walking escort requests, accessible shuttle contacts, temporary meeting point and acknowledgment. |
| Teachers and school staff | Staff-only class rolls and a separate receiving-adult confirmation. Unknown, present, unaccounted and pending handoff states remain distinct. |
| Hospital staff | Colleague requests, direct security and clinical contacts, escort, near-miss report and follow-up. |
| Patients and visitors | Silent bedside card, private staff conversation, nurse-call instructions, interpreter, patient advocate and accessible pickup. |

## Privacy and offline behavior

Requests contain the intended service, optional text and an optional manually entered meeting point. The receiving team can see the requester’s audience. The institutional server keeps private requests and recent replies for up to 30 days since the last update. Expired general notices are hidden immediately. Active school incident bulletins remain available until an explicit all-clear. Completed roll calls are pruned after seven days. Open rosters follow the institution’s directory and access assignments. These records use the Mac’s private journal database and are excluded from household snapshots, SMS and AI prompts.

A personal iPhone caches the role’s instructions and authorized class lists in protected storage excluded from backup. The app labels offline observations and offers explicit retry or discard. A conflicting observation requires reviewing the current roll before recording a fresh update. Unconfirmed assistance requests can be retried with the same ID. Finishing or clearing a local draft cannot retract an already received request.

For shared stations, use the browser with a dedicated `--shared` credential and the institution’s managed kiosk configuration. Each visitor gets a random session receipt. **Finish and clear**, hiding the page or 90 seconds without interaction clears the visitor’s view. The browser keeps the access credential in memory and removes it from the address bar. The next visitor cannot retrieve prior requests with the station credential alone. A shared credential cannot obtain staff assignments. The browser’s dedicated station path works without a personal phone.

## Local practice

```sh
.venv/bin/python drills.py --campus --port 18942
```

This starts a loopback service with a temporary database, fictional directory and short-lived access links. It prints the household drill link followed by a JSON object of institution links. Use distinct browser sessions for a requester and a responder. The simulated institution disables phone links. The browser needs to trust the local drill certificate to connect; the native app checks the pin in its access link.

## Oracle Radio

**Get Help → Oracle Radio** saves the instance’s HTTPS `uiEndpoint` and an intended channel label on the iPhone. Open the Oracle workspace, authenticate there, join a permitted channel and select its transmit control. Oracle manages the subscription, floor grant and audio. Saving a label in Jarvis does not join or verify a subscription. Oracle currently documents the supplied browser and mobile sign-in paths and does not establish a separate custom-app authentication contract. A native Jarvis radio transmitter would require an Oracle-supported client registration and an authorized test tenant. [Oracle architecture and authentication](https://docs.oracle.com/en-us/iaas/public-safety-security/overview.htm) · [Oracle operator guide](https://docs.oracle.com/en-us/iaas/public-safety-security/using-oracle-radio.htm)

## School emergency and reunification drill

Open **Get Help → School emergency help** on an iPhone, even before pairing. Guard also recognizes a report such as “I heard shots at school” locally. The U.S. call action opens Phone. When speaking would be unsafe, the screen explains text-to-911 availability. A user can read the response silently. In a connected practice institution, school emergency calls are disabled. [Calling or texting 911](https://kingcounty.gov/en/dept/kcit/data-information-services/911-program-office/how-to-call-911-using-modern-devices)

Run the complete fictional district on a Mac:

```sh
.venv/bin/python drills.py --school-drill --port 18942
```

1. Open the printed **elementary**, **family** and **responder** practice links in separate sessions. The **family** credential works for caregivers across school ages and never receives class rosters. In a real enrollment the existing school notification system must reach people who have no phone or whose app is closed.
2. Press Enter in the terminal to publish the first district bulletin through the practice TLS webhook. Students see their exact instruction, publisher, issue time and Jarvis receipt time. The authorized school office can also start and update its own incident in the browser or native workspace. Each source owns its incident’s revision stream.
3. Disconnect the **student client only** after it receives the bulletin. Leave the browser tab open, or reopen the cached personal iPhone workspace. Wait past the one-minute review time. The current instruction stays on screen, labeled last confirmed. Keep following school staff, first responders and the school’s official announcements.
4. Press Enter for the official update and again for reunification. The family account sees the school’s pickup wording. Staff can record firsthand presence, mark a separate need for assistance, and request a receiving adult’s confirmation. A class roll starts unconfirmed. Only school staff using the school’s release process authorize pickup. [School district guidance for families](https://www.seattleschools.org/departments/safety-security/faq/)
5. Press Enter for the explicit all-clear. Reconnect the student device. Verify the school’s exact words and times. A lost connection, expired review window, sensor event or silent phone cannot end an incident. Stop the practice server with Control-C.

While an active school bulletin is present, student and school staff iPhones suppress their routine check-in sounds and haptics, scripted rescue cues and Jarvis read-aloud prompts. Future check-in stages can resume after a verified all-clear. Caregivers choose whether to pause their own cues. An opted-in personal quiet setting lasts until the user turns it off. Previously authorized Mac contact deadlines and the district’s official alerts continue. Background and locked phones depend on the district’s existing notification system. The portal and iPhone fetch updates in the foreground. A dedicated shared kiosk clears its last visitor’s session, so it needs connectivity for the next visitor.

### District webhook contract

The included fictional district sends a JSON POST to `/campus/district-alerts` over TLS with an institution-specific bearer credential. The receiver takes the institution and publisher name from its credential binding. It has no roster, household or student-reporting access. The practice program issues its credential only in its temporary database. No live district or provider is configured by this exercise.

An operator integrating a future authorized district can issue or rotate a credential with `./jarvis campus-feed SITE --name "District notification service"` and disable it with `./jarvis campus-feed SITE --revoke`. Store its one-time output in the district integration’s secret store. The publisher’s approved notification system remains the source for off-app delivery.

| Field | Contract |
| --- | --- |
| `incident`, `revision` | Stable incident identifier and consecutive integer starting at 1. Retries of the identical revision return the same receipt. |
| `phase` | Start with `emergency`. Send `update`, `reunification` or explicit `all_clear` against the same incident. Further pickup instructions can follow an all-clear. |
| `issued`, `review_at` | Unix timestamps. A passed review time marks the instruction stale. The service separately records when it received the bulletin. |
| `wording`, optional `audiences` | Exact school-approved text. Each optional audience override replaces the default wording for that role. Available roles are `elementary`, `middle`, `high`, `college`, `teacher` and `family`. |
| `drill` | Boolean matching the institution’s practice/live configuration. |

A successful response contains `accepted`, `incident` and `revision`. A 409 means the event conflicts with the recorded version or an earlier revision is missing. Reconcile and replay the missing revisions in order. The practice program demonstrates the entire exchange, including certificate verification.
