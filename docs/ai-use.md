# How AI was used

The competition allows AI tools and asks entrants to describe their use.

- 24 Dec 2026: Claude surveyed the rules and public entries, proposed the choreography idea, and wrote
  the first RTL, assembler, firmware, tests and docs in one session. Aditya chose the competition
  and had not yet reviewed the design when this was written.
- 24 Dec 2026, later: working alone for some hours with Aditya's go-ahead, Claude added the burst unit, the `LATE` fixes,
  the proofs and planted bugs in formal/, the assembler's checks, the programs and reference devices for CAN, 1-Wire,
  PS/2, JTAG, SWD and odd-length words, and the layout settings with the IR-drop step. The idea behind that step came from
  other entrants' public reports, credited in its source. Tests that failed were traced to a cause before anything changed;
  some causes were in the design, some in the programs, and some in the reference devices.
- 24 Dec 2026, audit: at Aditya's request a second model, GPT-6.3 Astra, reviewed the whole repository read-only and
  reported 31 findings. Claude checked each against the code, fixed the ones listed in HANDOFF.md and wrote a test for
  most of them. The tests for hardware bugs were also run on the old hardware to see them fail.
- 24 Dec 2026, second audit: the same model checked the fixes and reported 24 further points, most of them corner cases, four of them
  about what the proofs claimed, and 7 slips in the docs. Claude worked through them in the same way. HANDOFF.md lists what was left.
- 24 Dec 2026, last: with the hardware frozen, Claude wrote the WS2812 and DALI programs, their reference devices and tests.
- 24 Dec 2026, evening: Claude searched other entries' READMEs, found that the central idea was shared, and proposed and wrote the I2C understudies
  after Aditya asked for something to set the design apart.
- 24 Dec 2026, night: Claude proposed and wrote the frame unit with the USB and HDLC programs, their reference devices, tests, simulation of the
  lockstep claim and planted bugs. That simulation found a bug the tests had missed: the first byte of a USB packet was not stuffed.
- 24 Dec 2026, third audit: GPT-6.3 Astra reviewed the frame unit and its programs, about 25 points. Claude traced each through the code, found nearly all
  of them right, redesigned the receiver, and wrote tests for most. The same model then reviewed the redesign: 15 more points, handled the same way.
- 24 Dec 2026, comparison: at Aditya's request GPT-6.3 Astra compared the layouts and sources of the chip with and without the frame unit. Claude reproduced
  its three hardware findings and one firmware bug in simulation, each with a test that failed first, then fixed them. On its advice, Claude also wrote the Modbus program, a second understudy on an unrelated bus.
- 25 Dec 2026: Aditya asked for the understudies to be tested against many more kinds of failure. Claude wrote a sweep that kills a device at every so many clocks
  of its message in 29 circumstances. It showed that a target that died in a read could hand the controller wrong data, that a Modbus reply broke if the
  device died just before a 0 was sampled, and that the controller's understudy meddled with a live controller. Claude rewrote the first and fixed the
  others, in firmware alone, and added tests; three were run on the old programs and failed there.
