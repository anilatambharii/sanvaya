# Design note: governed skills

**Status: a proposal. Nothing in this note is built.** It is for the maintainer to decide on, and for
any reviewer to attack. It says what was checked in the code, what was not, and what would be built
first.

## The idea in one paragraph

A *skill* is a folder with a `SKILL.md` file: instructions that a single agent loads to do one kind
of task well. The format began with Anthropic and, according to press reports we could not fully
verify, other tools now read it too. Sanvaya's agent runs already have a tool gate, grants, policy,
human approval and a Passport. A skill is third-party text that the model will follow as if it were
an instruction. **Governed skills** means Sanvaya treats that text as something an operator must
accept on purpose: pinned by hash, limited by the agent's capabilities, and written into the
Passport of every run that used it.

This is a different job from the one skills usually do. A skill normally makes an agent better. Here
a skill is also something that must be *trusted before use*, and recorded after.

## What was checked in the code

| Fact | Where | Why it matters |
|---|---|---|
| An agent can have `context_sources`: operator functions whose `retrieve(state)` returns `ContextItem`s each step | `config/agents.py`, `harness/runtime.py` | A skill can enter a prompt through a source that already exists. No change to the loop is needed for the first slice |
| A `ContextItem` of kind `system`, `instruction` or `task` can be `TRUSTED`. Every other kind, including a tool's output and a document, is `UNTRUSTED` **by type** and is fenced as data | Keelgate `context/_item.py` | **The central problem.** See the next section |
| The Passport already records, for each item offered to the model, its origin, trust, publication time and SHA-256 | `harness/record.py` (`_source`) | A skill's hash reaches the Passport without a new field. Only the origin label (`skill:<name>`) is new |
| The exposure approval already covers every setting of each agent, as a hash | `exposure/surface.py` (`config_sha256`) | Adding or changing a pinned skill in an agent's settings voids an exposure approval with no extra code |
| A tool must need a capability that the agent lists, or the agent does not load | `harness/runtime.py` (`load_agent`) | The agent's `capabilities` is already a ceiling. A skill must stay under it |
| The policy gets `PolicyContext.limits`, a dictionary of operator facts that the model cannot change | `harness/service.py`, Keelgate `policy/_types.py` | The names of the pinned skills can be given to the policy as facts |

**Not checked, and needed before building:** the exact `SKILL.md` specification (we have only press
summaries, and the official page was not read); what `LoopState` holds, which decides whether a
source can tell that the model *asked* for a skill; and whether Keelgate can restrict the tools
shown to the model for one step.

## The central problem: a skill is outside text that acts as an instruction

Keelgate's rule is that only text the harness wrote can be trusted as an instruction. A skill is
written by someone else. There are two wrong answers:

- Load it as a `document`. It becomes `UNTRUSTED` and is fenced with a notice that the model should
  treat it as data. The model may then ignore it, and the skill does not work.
- Load it as an `instruction` without any check. Text from anywhere is now trusted. This turns every
  skill file into a way to give the agent orders.

**The proposal:** a skill is `UNTRUSTED` until an operator *pins* it. Pinning means the operator
reads the skill, writes its SHA-256 into the agent's settings, and from then on Sanvaya loads it as
a `TRUSTED` `instruction`, from a source that the harness owns, only if the file's hash still
matches. Pinning is the act of the operator taking responsibility, which is what "harness-authored"
should mean for text from outside. An unpinned skill is never loaded. A skill whose file has changed
since it was pinned stops the agent from starting.

**A pin is not a safety check.** A pinned skill can still be harmful or wrong. It runs with the
agent's capabilities, subject to the policy and any approval. The pin means the text is the text
that someone reviewed, nothing more.

## First slice: static pinned skills (S1)

An agent lists skills in its settings:

```yaml
agents:
  - name: refunds
    capabilities: ["orders:read", "refunds:paper_issue"]
    skills:
      - path: skills/refund-policy/SKILL.md
        sha256: "<64 hex characters>"
```

At start-up Sanvaya, for each skill:

1. Reads the file as bytes, with a size limit, and refuses a link that leaves the folder.
2. Checks the SHA-256 against the pin, and refuses to start on a mismatch.
3. Parses the front matter with a safe YAML loader and a size limit. It needs a name and a
   description.
4. Offers the body to every step as a `TRUSTED` `instruction` with origin `skill:<name>`, through a
   context source that Sanvaya supplies. The bytes are kept in memory, so the file cannot change
   under a running server.
5. Gives the policy the list of pinned skill names in `limits`, so a rule can depend on them.

Nothing else is done with a skill. In particular:

- **No scripts or other files in the skill folder are run or read.** Only `SKILL.md`.
- **No download, no marketplace, no automatic update.** A new version is a new pin.
- **No model-chosen loading** in this slice. Every pinned skill is in every step.

The Passport shows each skill's name and hash for every step it was in, through what it already
records. A test should show that a changed byte in a skill file stops the agent from starting, and
that the hash in the Passport equals the pinned hash.

## Later slices

| Slice | What | Needs |
|---|---|---|
| S2 | `sanvaya skills show <path>` prints the name, description and hash and the full text, and `skills pin` writes the pin into the file after a person confirms at a terminal | Nothing new. It follows the pattern of `expose approve` |
| S3 | A skill may declare the tools it needs. Sanvaya refuses to load it if they are not within the agent's `capabilities`. The declaration is **advisory**: the policy still decides each call | The real `SKILL.md` field names |
| S4 | The model picks a skill when it needs it, so that only a short description is in context until then | **Open.** A tool's answer is untrusted by type, so the body must reach the model through a harness-owned source that reads `LoopState`. Not verified that it can |
| S5 | While a skill is active, only the tools it declares are offered | **Open.** Needs Keelgate to restrict the registry for a step. Not verified |

## What this would not do

- It does not make a skill safe. See "A pin is not a safety check".
- It does not defend against the operator pinning a bad skill, or a pinned skill that was bad from
  the start.
- It does not constrain what the model does *with* a trusted instruction beyond what grants, policy
  and approvals already do.
- It does not protect against a model that ignores or misreads a skill.

## New risks to put in the threat model

- **Skill as a prompt-injection path.** A skill that was reviewed can still hold a hidden
  instruction. Reviewing is by a person, and people miss things.
- **A pinned file changed later.** Handled by the hash check at start-up and by keeping the bytes in
  memory. A restart picks up whatever is on disk and checks it again.
- **Path tricks.** A skill path that is a link, or climbs out of the folder. Handled by refusing
  links and resolving the path before reading.
- **Large or hostile files.** A size limit, a front-matter size limit, and a safe YAML loader.
- **Trust drift.** An operator who pins without reading. Nothing in software stops that, and the
  docs should say so plainly.

Not claimed: any figure about how many skills in the wild are malicious. We found a number in one
blog post and could not verify it.

## Why this might matter, and why it might not

The case for it: if single agents with skills become the common way to build agents, then the text
of those skills is the new thing to govern, and Sanvaya already has the governing parts (grants,
policy, approvals, Passports) in one place under the operator's control.

The case against, stated plainly: **there is no evidence yet that anyone wants this.** No outside
person has used Sanvaya or reviewed it. The way to find out is to build S1 and S2, put them in front
of a few real users, and watch whether they pin skills, read them first, and use the Passport.
If they do not, stop.

## Decisions needed from the maintainer

1. Build S1 and S2, with the warning that they are a guess at what operators need?
2. Name for the setting: `skills` on an agent, as above, or something else.
3. Read the official `SKILL.md` specification before writing code, and put its version in the docs.
   This should happen first.
