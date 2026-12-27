# Who is it? Quiet for you, a name for deliveries, a warning for strangers

Status: approach B, chosen by the owner and built on 2026-12-26 (known.py, sight.py). No private details in this file: the repository is public.

**Why.** Person alerts speak for everybody, so the owner is announced at their own door. Wanted: silence when it is the owner,
"UPS is here" for a delivery (UPS, FedEx, Amazon, also USPS and DHL), and a clear alert for a stranger.

**Goals.** One line per visit, with the right name. Everything stays in the log, also what was not said.
**Not goals.** Looking up strangers anywhere, faces from cameras on the public street, opening or unlocking anything.
**It fails if** it is silent for a stranger, or says a company or a name that is wrong.

## What was found
- Only one of the alert cameras reads faces, and only about one person event in three there has a face; at night far fewer. A face alone is not enough.
- Protect reads the plates of regular visitors reliably. The regular truck of a delivery company has one too, so it can be recognized without a picture.
- The model names delivery trucks from the small copy without plates; a second picture a few seconds later finds more of them. Reading logos
  on the Mac does not work.
- Phones change access points at night while nobody moves, so "it joined the Wi-Fi" is only a clue after a real absence.

## Approaches
A. Face only: least work, misses about two thirds of the visits. B. Several clues together. C. Own face recognition on the Mac: all cameras,
most work, more wrong matches, no better at night. B was recommended; the owner added deliveries to it.

## Design (B)
Order of the decision, for a person or a car at an outdoor alert camera:
1. **Delivery** recognized: say the company, 07:00 to 21:00, also when the owner is around.
2. **Known**, by a clue from the last 10 minutes: a face named in Protect, the plate of an own car, or the owner's own phone (one device,
   not any "iPhone") back after a real absence, or on an access point next to that camera (by day). Merely being home is no clue. Silent, logged.
3. **Known, but more people than known**: "Someone's with you at the ... camera."
4. **Nobody known**: the alert as today, after up to 15 s for a face. No wait from 22:00 to 06:00 or with nobody home.

Deliveries: a second picture when a truck or a box has no name yet, and the plate of a regular truck (`./jarvis cars`). Only the small copy without
plates goes to the model. Not built: package mails as a hint.

Plates: own cars by keyed hash, as now. The plate of a car that was never here before is kept on the Mac for 30 days, for questions; it is not
sent to the model, spoken, or shown on the remote display. Faces stay in Protect; Jarvis stores names only.

Never silenced: urgent alerts and Lockdown. When the gateway can't be read there are no clues, so Jarvis speaks.

## Left to the builder
Where the clues live (a small module of its own), names of settings, tests with made-up people and plates. README and config.example.yaml change too.
