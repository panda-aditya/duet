# Duet instruction set

A program describes a whole exchange. Each instruction names the **party** that performs it:
`.A`, `.B` or `.all` (the default, but not for instructions that drive a pin or take from a queue: those
need `.A` or `.B`). A thread runs the program in one **role**: A, B or monitor.
The party named acts; everyone else observes the same step. A monitor computes along with `.all` and
never drives a pin. A party that has quit is a monitor too.

## Time

Each thread has a virtual time `T`, in clocks. A timed instruction takes an offset `+d1`, `+d2`
or `+d3` (host-set registers), or none. The offset moves `T` forward **for every party**, so all
of them share one timeline. Pin changes and samples land exactly at `T`. Whoever observes an
`edge` sets its own `T` to the moment that edge happened, compensated for the 3-clock input path.

- With an offset, a step is a deadline. Missing it sets the sticky `LATE` flag. An edge made late still
  counts from the moment it was made, so the parties stay together.
- Without an offset, it means "as soon as possible after T", and is never late. Parties that sample this
  way each do it in their own time, so the line has to hold still meanwhile.
- An observer that finds the line already at the level it was going to wait for came too late to know when
  the edge was. That sets `LATE` too.
- So as long as no party is `LATE`, all of them hold the same `T` and the same samples. formal/ checks this.
- Largest offset: 31743 clocks. A thread whose T runs more than 1024 clocks ahead of the clock waits before its
  next instruction.
- T never gets more than 16384 clocks old. After a longer wait it follows the clock. An offset from it, a timeout from it
  and a calculation with it then count as `LATE`: use `anc` after a wait.
- The host gives every thread of a conversation the same `d1`-`d3`, and the same `k` if the program uses
  `k` for more than one party's own business.

One instruction slot is 4 clocks. A thread waits for its previous pin event before it continues.

## Instructions

Lines are logical (0-3); the host maps each to a physical line.

| Instruction | The named party | Everyone else |
|---|---|---|
| `edge.P line v [+d] [wired] [to=dN]` | drives `line=v` at T. `wired`: then waits until the line really is `v` | waits for `line=v`, no earlier than T; T becomes the time of the edge. On timeout, F=1 and T is the deadline |
| `set.P line v [+d]`, `rel.P line [+d]` | drives, or releases, at T | only T moves |
| `put.P line [src] [+d] [lsb]` | drives the next bit of `o` (or `last`, `f`, `x` bit 0) | only T moves |
| `get.P line [+d] [lsb]` | **all parties** sample the line at T into the stream of P (`sa` or `sb`) and into `bit` | same |
| `chk line v [+d]` | **all parties**: F = (line at T is not `v`) | same |
| `offer.P l1=v1 l2=v2` or `l2~` | chooses: F = "my message has ended" | waits for whichever happens first; F=0 for the first, 1 for the second. `l2~` means "l2 differs from the last sampled bit" |
| `pull.P [nb]` | takes a byte from the host queue into both halves of `o`, waiting unless `nb`; with `nb`, F = "there was nothing". After the last byte it yields all 0 (all 1 if tagged restart) and marks the message ended | nothing |
| `push.P [hi]` | nothing | passes the byte received from P to the host |
| `anc.P` | T = max(T, now + 8) | nothing |
| `quit.P` | if F, let go of all pins and carry on as a monitor, without `push`, until `clr` | nothing |
| `fault.P`, `clr`, `halt`, `nop` | set the fault flag; reset message state; stop and release pins | |
| `stream.P ck da db +dN [cpol] [cpha] [lsb]` | clocks bytes, dN per half period, until its message ends | takes the clock as it comes, until the line not named here goes high |
| `burst.P ck da db +dN [cpol] [cpha] [lsb]` | clocks the number of bits in `c`, 1 to 16 | takes the clock as it comes |
| `frame.P line +d2\|+d3 pair\|flag [nrzi] [msg [nb]] [to] [quiet]` | sends one frame, see below | receives it |
| `mov add sub and xor` `.P rd rs` | rd = rd op rs (`mov`: rd = rs) | nothing |
| `cmpb.P`, `cmp.P` | F = low bytes, or words, differ | F = 0 |
| `crc.P rd rs [lsb]` | one CRC step of `rd` with polynomial `rs` and the last sampled bit | nothing |
| `ldi r imm8`, `ldih r imm8` | all parties: load low byte (clears high), load high byte | same |

Registers: `o sa sb c x y k t`. After `edge` following an `offer`, observers do not wait again:
the offer already saw that edge.

In a `stream` or `burst`, A drives `da` from its `o` and B drives `db`, and all parties sample both, into
`sa` and `sb`. The burst unit does this on every clock without the program, so a bit can take as little as
6 clocks. `stream` also moves the bytes: it pulls each party's from its queue and pushes what the others
said. A controller with nothing to send pauses the clock; a target sends zeros. A frame that ends inside a
byte sets the fault flag. As a `stream` ends, B lets go of its data line. With `lsb`, received bits arrive in the
top of `sa` and `sb`: read them with `push hi`. Every party must reach a burst before the clock's second edge: nothing on the
pins can tell one that comes later that it missed a pulse. The programs in fw/ leave time for this
between the select and the first clock.

### Frames without a clock line

`frame` sends or receives a whole frame whose clock is in the data: bit stuffing, optional NRZI (a 0 changes the level, a 1
does not), bytes lsb first. The offset is the length of a bit, at least 4 clocks. The unit runs on every clock, and each
receiver takes its timing afresh from every change of the line. **All parties receive**, the sender too. There are two framings:

- `pair`: USB's. The line and its neighbour (0 with 1, 2 with 3) carry opposite levels, and the named one idles high.
  A frame starts with seven 0s and a 1 (sent for you), has a 0 stuffed in after six 1s, and ends with both lines low for
  two bits and one bit of idle. The first byte is a PID: its halves are each other's complement. The sender starts two bits
  after T, or as soon as it can. The last bit may arrive stretched into two, as USB allows for hubs.
- `flag`: HDLC's. A frame stands between 01111110 flags, with a 0 stuffed in after five 1s. It needs `msg`, and takes no `nb`.

With `msg` the sender takes one message from its queue, once all of it is there or the queue is full. With `nb` too it
does not wait: if there is none, it sends the high byte of `o` alone. Without `msg` it always sends just that byte. A message whose
last word is tagged restart is chained to the next one: they count as there only together. A sender whose queue runs dry inside a frame
is `LATE`. With `to`, F=1 if nothing has begun `d1` after T; a sender that starts later than that is `LATE`. `d1` must be at least 9 bits.

Every byte goes to the hosts of the others as it comes, the first of a frame marked. `quiet` (only with `pair`) leaves out
the other party's host, not a monitor's. Afterwards, for every party:

- T is the moment the pair went idle, or the time of a sample inside the closing flag;
- F says that the frame was bad: cut inside a byte, seven 1s in a row (which also ends it), both lines of a pair high, a pair that did not go idle
  after both lines were low, a first byte that is no PID, or timed out (T is then the deadline). A sender also gets it if it does not hear its own frame end.
  Then `x`, `sa` and `sb` are 0. F is private in one case: a party that listens and finds no room in its receive queue gets F and `OVF`, so that it
  does not acknowledge what its host never got. A frame leaves the queue's last place free: what the program pushes about a frame it has accepted always fits;
- `sb` holds the first byte of this frame, and above it that of the frame before; `sa` the last 16 bits;
- `x` is a CRC with polynomial `y`, bits reversed, that started from all 1s. With `pair` it leaves out the first byte. A good
  frame leaves a constant;
- the sampled bit is 1, with F, after both lines of a pair were low for more than 8 bits: a USB reset. Otherwise a pair leaves 0.

What is no frame at all does not end the instruction: a spike, both lines low for a short time without data (USB's keep-alive), flags, or
less than a byte between them. It goes on looking, until the timeout if there is one. A pair held low, or a line that changes faster than the
bits do, holds the instruction all the same. With `to`, `d1` and two bits together must stay under 16384 clocks.

Whoever starts to listen in the middle of a pair's sync still gets the frame, up to 8 bits after T. Whoever comes later is `LATE` with `to`, and without
it if the line is low just then. With `flag`, nothing notices a party that looks only after an opening flag has begun: it misses that frame. The next USB packet may
come 2 bits after the last, so at 5 clocks per bit there is time for 9 instructions, the next `frame` included.
Two frames may share one flag. The unit keeps listening after a closing flag, so the program has 6 bits to reach the next `frame` on the same
line; no other timed instruction may come between. If it takes longer and data has come, that frame is lost and the party is `LATE`.

Branches: `jmp`, `bf`/`bnf` (F), `b1`/`b0` (last sampled bit), `bsa1`/`bsa0` (bit 0 of `sa`),
`djnz` (c), `blast`/`bnlast`, `bA`/`bnotA`. **Rule:** a branch that changes the shared conversation
must test something seen on the wire, or something everyone computed from it. `blast`, `bnlast`, `bA`, `bnotA` and `cmp` results are private
to one party, so those paths must rejoin before the next timed step.

The assembler follows which registers the parties can disagree on, T included, and refuses a program that breaks
this rule. After an edge with a timeout T counts as private until the next edge without one, because the party that
makes the edge knows nothing of the timeout. It also refuses

- an `offer` that its party does not follow up with the edge it promised, on every path;
- a loop that a party can go round alone for ever, without a wait or anything that changes what the loop tests;
- a jump to the end of the program, where there is no instruction.

## Assembler directives

| Directive | Meaning |
|---|---|
| `.line name n` | names logical line n |
| `.def NAME text` | `$NAME` stands for the text, unless the command line gives another (`-D NAME=text`) |
| `.macro name` ... `.end` | `name` on a line of its own stands for these lines. A label ending in `@` is new each time |
| `.apart` ... `.together` | the parties run this part each in its own time, for example to find an idle bus, and the next edge brings them back in step. The rule above does not apply inside. A frame that ends with silence instead of an edge needs this too: fw/ws2812.duet and fw/dali.duet |

## Encoding

| 15:12 | 11:10 | 9:8 | 7:6 | 5 | 4 | 3:0 | |
|---|---|---|---|---|---|---|---|
| 0 | party | | 7:4 = nop, halt, anc, clr, fault, quit | | | | control |
| 0 | party | line | 7 = 1, 6 = d3 | msg | nrzi | 3 pair, 2 flag (both: pair quiet), 1 nb, 0 to | frame |
| 1 | party | line | offset | v | wired | 3:2 timeout | edge |
| 2 | party | line | offset | v | release | | set, rel |
| 3 | party | line | offset | lsb | 4:3 source | | put |
| 4 | party | line | offset | lsb | | | get |
| 5 | | line | offset | v | | | chk |
| 6 | party | line 1 | line 2 | v1 | v2 | 3 = toggle | offer |
| 7 | party | 9 = push, 8 = high byte | 7 = nb | | | | pull, push |
| 8, 11 | 11 cpha, 10 party | clock line | offset | first edge rises | 4:3 A's line | 2:1 B's line, 0 lsb | stream, burst |
| 9 | party | 9:7 function | | 6:4 rd | | 3:1 rs, 0 lsb | ALU |
| 10 | 11:9 register | 8 = high | 7:0 value | | | | ldi |
| 12-15 | 13:10 condition | 9:0 address | | | | | branch |
