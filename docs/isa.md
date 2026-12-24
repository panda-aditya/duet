# Duet instruction set (v0)

A program describes a whole exchange. Each instruction names the **party** that performs it:
`.A`, `.B` or `.all` (the default). A thread runs the program in one **role**: A, B or monitor.
The party named acts; everyone else observes the same step. A monitor never acts.

## Time

Each thread has a virtual time `T`, in clocks. A timed instruction takes an offset `+d1`, `+d2`
or `+d3` (host-set registers), or none. The offset moves `T` forward **for every party**, so all
of them share one timeline. Pin changes and samples land exactly at `T`. Whoever observes an
`edge` sets its own `T` to the moment that edge happened, compensated for the 3-clock input path.

- With an offset, a step is a deadline. Missing it sets the sticky `LATE` flag.
- Without an offset, it means "as soon as possible after T", and is never late.
- Largest offset: 32767 clocks.

One instruction slot is 4 clocks. A thread waits for its previous pin event before it continues.

## Instructions

Lines are logical (0-3); the host maps each to a physical line.

| Instruction | The named party | Everyone else |
|---|---|---|
| `edge.P line v [+d] [wired] [to=dN]` | drives `line=v` at T. `wired`: then waits until the line really is `v` | waits for `line=v`, no earlier than T; T becomes the time of the edge. On timeout, F=1 |
| `set.P line v [+d]`, `rel.P line [+d]` | drives, or releases, at T | only T moves |
| `put.P line [src] [+d] [lsb]` | drives the next bit of `o` (or `last`, `f`, `x` bit 0) | only T moves |
| `get.P line [+d] [lsb]` | **all parties** sample the line at T into the stream of P (`sa` or `sb`) and into `bit` | same |
| `chk line v [+d]` | **all parties**: F = (line at T is not `v`) | same |
| `offer.P l1=v1 l2=v2` or `l2~` | chooses: F = "my message has ended" | waits for whichever happens first; F=0 for the first, 1 for the second. `l2~` means "l2 differs from the last sampled bit" |
| `pull.P [nb]` | takes a byte from the host queue into `o`, waiting unless `nb`. After the last byte it yields all 0 (all 1 if tagged restart) and marks the message ended | nothing |
| `push.P [hi]` | nothing | passes the byte received from P to the host |
| `anc.P` | T = max(T, now + 8) | nothing |
| `quit.P` | if F, stop acting and carry on as a silent observer until `clr` | nothing |
| `fault.P`, `clr`, `halt`, `nop` | set the fault flag; reset message state; stop and release pins | |
| `mov add sub and xor` `.P rd rs` | rd = rd op rs | nothing |
| `cmpb.P`, `cmp.P` | F = low bytes, or words, differ | F = 0 |
| `crc.P rd rs [lsb]` | one CRC step of `rd` with polynomial `rs` and the last sampled bit | nothing |
| `ldi r imm8`, `ldih r imm8` | all parties: load low byte (clears high), load high byte | same |

Registers: `o sa sb c x y k t`. After `edge` following an `offer`, observers do not wait again:
the offer already saw that edge.

Branches: `jmp`, `bf`/`bnf` (F), `b1`/`b0` (last sampled bit), `bsa1`/`bsa0` (bit 0 of `sa`),
`djnz` (c), `blast`/`bnlast`, `bA`/`bnotA`. **Rule:** a branch that changes the shared conversation
must test something seen on the wire. `blast`, `bnlast`, `bA`, `bnotA` and `cmp` results are private
to one party, so those paths must rejoin before the next `edge`. The assembler does not check this yet.

## Encoding

| 15:12 | 11:10 | 9:8 | 7:6 | 5 | 4 | 3:0 | |
|---|---|---|---|---|---|---|---|
| 0 | party | | 7:4 = nop, halt, anc, clr, fault, quit | | | | control |
| 1 | party | line | offset | v | wired | 3:2 timeout | edge |
| 2 | party | line | offset | v | release | | set, rel |
| 3 | party | line | offset | lsb | 4:3 source | | put |
| 4 | party | line | offset | lsb | | | get |
| 5 | | line | offset | v | | | chk |
| 6 | party | line 1 | line 2 | v1 | v2 | 3 = toggle | offer |
| 7 | party | 9 = push, 8 = high byte | 7 = nb | | | | pull, push |
| 9 | party | 9:7 function | | 6:4 rd | | 3:1 rs, 0 lsb | ALU |
| 10 | 11:9 register | 8 = high | 7:0 value | | | | ldi |
| 12-15 | 13:10 condition | 9:0 address | | | | | branch |
