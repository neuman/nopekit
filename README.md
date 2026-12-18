# nopekit

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/nopey.png">
  <img src="docs/img/nopey-transparent.png" width="180" alt="Nopey the honey badger, Nopekit's mascot">
</picture>
</p>

## What Is Nopekit?

**Nopekit gives your AI agent engineering checks that can say “nope.”** It's a plugin for Claude Code, Codex, Cursor and Antigravity that helps you turn an idea into a physical design, test it against math, physics and engineering tools, and see what still needs work.

It's based on the [Grounding by Falsification](https://github.com/neuman/nopekit/blob/main/grounding_by_falsification.pdf) approach. AI has gotten very good at making believable proposals for all sorts of things both digital and physical but it is especially good at coding. The problem is that it's still not great at figuring out which proposals are actually good on its own. Grounding by falsification is the idea that we need to wrap AI with something outside itself that can check its work and say "nope" using trusted reasoning/math/physics/etc. Nopekit turns that approach into an extensible framework with room for plugins that can falsify proposals across any domain but especially physical design work.

**You describe what you want. The agent proposes a design. Independent checks try to break it.** Nopekit records the results and the reasons behind each design choice, then shows them on a project site. When the design changes, affected results become stale until checked again. Assumptions and tests that need a real prototype stay visible.

For example: “This shelf must carry 10 kg” becomes a load and a deflection limit. The agent designs a bracket; a beam check rejects it if it sags too far; a printability check rejects walls that are too thin. You can follow what failed, what changed, and why the next candidate is better.

[See It In Action](#see-it-in-action) · [Built With Nopekit](#built-with-nopekit) · [Built In Packs](#built-in-packs) · [External Packs](#external-packs) · [Getting Started](#getting-started)

## See It In Action

**[PETGasus](https://neuman.github.io/PETGasusDrone/) is a quadcopter with a frame designed to print in one piece.** Its project site connects the design you can see with the requirements, decisions and evidence behind it.

[![PETGasus project site showing the drone and its grounding map](docs/img/site-example.png)](https://neuman.github.io/PETGasusDrone/)

[**Explore the live site →**](https://neuman.github.io/PETGasusDrone/) · [**Read the project repository →**](https://github.com/neuman/petgasusdrone)

The design history includes disconnected frames, thin walls and a frame that sagged far more than its optimizer predicted. Those rejected candidates are part of the record. The site shows what passed, what failed and what still waits on a physical build.

For smaller starting points, explore the [bracket example](examples/bracket/README.md), which runs without extra dependencies, or the [motorcycle airflow example](examples/motorbike/README.md), which uses OpenFOAM and ParaView.

## Built With Nopekit

**Real projects, each with a live site showing its design and the evidence behind it.** Click a picture to explore one.

<table>
<tr>
<td width="33%" valign="top" align="center">
<a href="https://neuman.github.io/PETGasusDrone/"><img src="docs/img/showcase/petgasus.png" alt="PETGasus, a micro drone with a topology-optimized printed frame, four motors and propellers"></a>
<br><b><a href="https://neuman.github.io/PETGasusDrone/">PETGasus</a></b>
<br>A no-solder, 3D-printed, topology-optimized micro drone for an adult and a kid to build together.
<br><a href="https://github.com/neuman/PETGasusDrone">Repository</a>
</td>
<td width="33%" valign="top" align="center">
<a href="https://neuman.github.io/kitchenremod/marketing/"><img src="docs/img/showcase/kitchenremod.png" alt="A 3D model of a remodeled kitchen and the rooms around it"></a>
<br><b><a href="https://neuman.github.io/kitchenremod/marketing/">Kitchen Remod</a></b>
<br>A kitchen remodel as one model: a price catalog, NKBA planning-guideline checks and a 3D configurator.
<br><a href="https://github.com/neuman/kitchenremod">Repository</a>
</td>
<td width="33%" valign="top" align="center">
<a href="https://neuman.github.io/openfm/marketing/"><img src="docs/img/showcase/openfm.png" alt="OpenFM, a pocket FM synthesizer with a translucent printed case, knobs, keys and a small screen"></a>
<br><b><a href="https://neuman.github.io/openfm/marketing/">OpenFM</a></b>
<br>An open-source, 3D-printable pocket FM synthesizer, binary-compatible with the M-VAVE FM-1.
<br><a href="https://github.com/neuman/openfm">Repository</a>
</td>
</tr>
</table>

**Built something with Nopekit? We want to show it here.** Open a [pull request](https://github.com/neuman/nopekit/pulls) that adds your project to this table: a link to its site or repository, one sentence on what it is, and a picture under `docs/img/showcase/`. Projects of any size and any domain are welcome, finished or not.

## Built In Packs

Packs give the agent tools for a domain. A **proposer** makes a candidate; a **falsifier**, called a **gate**, checks it. One design can use several packs: a drone frame needs structural, printing, geometry and cost checks.

**Falsifiers**

These fourteen packs ship with Nopekit. Gates emit verdict-bound scientific visuals directly from their runs — native solver outputs where a solver runs (ParaView/OpenFOAM fields, CalculiX stress, OpenWInD spectra, KiCad renders, ANSUR 1988 reach maps, OpenModelica plots) and publication-style scientific plots for zero-dependency analytic packs — which embed inside the grounding map's claim drawer and boards below. Click a pack name for its gates, sources, setup and limits.

| Example | Pack and what it checks | Basis and sources |
|---|---|---|
| <img src="docs/img/packs/hand-ergonomics.png" width="360" alt="ANSUR 1988 thumb-reach accommodation contours across a handheld device face with grip centres and control positions"><br>ANSUR 1988 thumb-reach contours | [**hand-ergonomics**](packs/hand-ergonomics/PACK.md) · 2 gates<br>Subject-by-subject thumb and index-finger reach accommodation from ANSUR 1988 (2,208 women, 1,774 men), held to the exported 3D scene (`ergo.layout_agrees`). | **1 sourced · 1 model-only**<br>ANSUR 1988 per-subject anthropometry & Kong/Lowe grip anchor. Layout agreement needs trimesh, NumPy and manifold3d. |
| <img src="docs/img/packs/firmware-ci.png" width="360" alt="Firmware OTA flash partition utilization and resolved Kconfig BLE transmit power compliance against grant ceiling"><br>Firmware CI replay, flash fit &amp; BLE TX audit | [**firmware-ci**](packs/firmware-ci/PACK.md) · 5 gates<br>Replays the GitHub Actions firmware build in its own containers (`act`), audits CI error masking, checks app flash/OTA slot fit, deep-sleep wake sources and BLE TX power against the radio grant. | **1 established · 4 sourced**<br>ZMK, Zephyr, NCS, ESP-IDF, QMK, Arduino and PlatformIO builds via `act` + Docker; Kconfig and partition table parsers. |
| <img src="docs/img/packs/acoustics-wind.png" width="360" alt="OpenWInD log-magnitude acoustic impedance spectrum showing closed-hole and open-hole resonance dips"><br>OpenWInD two-note impedance spectrum | [**acoustics-wind**](packs/acoustics-wind/PACK.md) · 4 gates<br>Helmholtz cavity pitch, two-note tone-hole interval, jet sounding mouth pressure and acoustic compactness validity, with scientific impedance and pressure plots. | **4 sourced**<br>Rayleigh/Chanaud Helmholtz acoustics and Fletcher &amp; Rossing edge-tone coupling. No extra dependencies. Pair with `openwind` (shown) or a physical tuner for printed parts. |
| <img src="docs/img/packs/pcb-kicad-esd-baseline.png" width="360" alt="Rendered KiCad ESD protection baseline board with routed traces and pin headers"><br>Check the board, schematic, battery &amp; antenna rules | [**pcb-kicad**](packs/pcb-kicad/PACK.md) · 18 gates<br>KiCad 8/9/10 DRC, ERC, schematic parity, pin names, trace heating, fab limits, ngspice, enclosure fit, land patterns, battery/PMIC rules, connector mis-mating, USB-C and BLE antenna keep-outs. | **6 established · 9 sourced · 3 model-only**<br>KiCad, ngspice and CadQuery; IPC-2221, USB-C and fabricator limits. A clean rule check does not establish a correct circuit. |
| <img src="docs/img/packs/cad-solid-enclosure-baseline.png" width="360" alt="Three-part enclosure baseline showing lifted cover, housing, carriage and guide roller checked for closure, wall thickness and clearance"><br>Do all parts close, fit and clear each other? | [**cad-solid**](packs/cad-solid/PACK.md) · 8 gates<br>Closed solids, collisions, minimum clearance, per-part &amp; boxed wall thickness, bounding envelope and assembly connectivity. | **2 established · 6 model-only**<br>trimesh's volume &amp; boolean checks; Nopekit's ray-cast wall and assembly checks. Needs trimesh, NumPy and manifold3d. |
| <img src="docs/img/packs/fdm-print-printed-frame.png" width="360" alt="Four views of the PETGasus drone frame as drawn for printing"><br>A drone frame designed to print in one piece | [**fdm-print**](packs/fdm-print/PACK.md) · 8 gates<br>Thin walls, overhangs, bridges, bed fit, layer direction, print time estimate and full OrcaSlicer slicing (`fdm.slice`). | **8 model-only**<br>Printing heuristics with documented thresholds plus optional OrcaSlicer replay. Mesh checks need trimesh and NumPy. A pass still needs a real print. |
| <img src="docs/img/packs/topology-simp-stress.png" width="360" alt="CalculiX stress field on the independent cantilever control, with the checked region and displacement identified"><br>Check the exported shape with a different solver | [**topology-simp**](packs/topology-simp/PACK.md) · 4 gates<br>Material volume, static displacement and stress in a stated region. CalculiX meshes the exported STL independently of the optimizer; checks include mesh refinement and load equilibrium. | **3 established · 1 model-only**<br>trimesh and CalculiX results, with model-input guards. Requires trimesh, NumPy, Gmsh and CalculiX 2.21. Linear isotropic static checks; printing and physical tests remain separate. |
| <img src="examples/motorbike/site/assets/figures/aero.converged/5dd15b2904d35f7d-27e0c212/aero.hero.2a9d1b44ebf4.png" width="360" alt="Motorcycle and rider coloured by surface pressure, surrounded by airflow tracks"><br>Air around a motorcycle and rider | [**aero-openfoam**](packs/aero-openfoam/PACK.md) · 9 gates<br>Drag, mesh quality, convergence and wall treatment for turbulent external flow. The motorcycle example's drag claim is still unresolved. | **3 established · 4 sourced · 2 model-only**<br>OpenFOAM; published domain, convergence and grid-error methods. Needs ESI OpenFOAM v2606; ParaView 6.2 for pictures. |
| <img src="docs/img/packs/beam-analytic.svg" width="360" alt="Illustrated cantilever bending under a 300 newton load, with the highest bending stress at its root"><br>Beam-pack baseline, illustrated | [**beam-analytic**](packs/beam-analytic/PACK.md) · 8 gates<br>Bending, sag, buckling, shear and fastener bearing, with guards on where beam theory applies. | **7 sourced · 1 model-only**<br>Standard strength-of-materials formulae. No extra dependencies. Applies to beam-like members, not arbitrary meshes. |
| <img src="docs/img/packs/cfd-openfoam.png" width="360" alt="Calculated velocity and pressure fields along a channel, with measurement planes marked"><br>Pressure loss through an oil channel | [**cfd-openfoam**](packs/cfd-openfoam/PACK.md) · 6 gates<br>Laminar pressure drop after checking flow regime, mesh quality, convergence and mesh independence. | **3 established · 2 sourced · 1 model-only**<br>OpenFOAM and published grid-convergence methods. Needs ESI OpenFOAM v2606; ParaView 6.2 for pictures. |
| <img src="docs/img/packs/thermal-analytic-solar-charging.png" width="360" alt="Solar irradiance over two weeks and the cumulative salt charged in a heat-storage model"><br>Solar charging &amp; handheld skin temperature | [**thermal-analytic**](packs/thermal-analytic/PACK.md) · 11 gates<br>Heat loss, cooling, temperature, fins, solar collection, stagnation and sealed handheld average skin temperature across power states. | **10 sourced · 1 model-only**<br>Heat-transfer correlations; Duffie &amp; Beckman and ASHRAE solar models; Churchill-Chu handheld shell balance. No extra dependencies. |
| <img src="docs/img/packs/openmodelica-simulation-result.png" width="360" alt="Heat-flow and temperature-difference plots from a solar Stirling system simulation"><br>A solar Stirling system over a day | [**openmodelica**](packs/openmodelica/PACK.md) · 8 gates<br>Equation balance, compilation, simulation completion and simulated values against their limits. | **4 established · 4 model-only**<br>OpenModelica's own checks and results, plus source and consistency checks. Solver gates need `omc`. |
| <img src="docs/img/packs/fluids-analytic-boat-hull.png" width="360" alt="A small boat hull with internal compartments"><br>A hull that must float and stay upright | [**fluids-analytic**](packs/fluids-analytic/PACK.md) · 7 gates<br>Buoyancy, freeboard, stability, drag and pipe pressure loss. | **7 sourced**<br>Textbook hydrostatics and flow correlations, within their stated regimes. No extra dependencies. |
| <img src="docs/img/combos/site-cost-against-budget.png" width="360" alt="PETGasus project cost breakdown compared with its budget"><br>The whole build against its budget | [**sourcing**](packs/sourcing/PACK.md) · 7 gates<br>Missing prices, cost overruns, lead times, minimum orders and single-source parts. | **1 sourced · 6 model-only**<br>Vendor process rules and procurement checks on your recorded bill of materials. Offline; no live stock search. No extra dependencies. |

**How much should you trust a check?** Each gate declares where its logic comes from:

- **Established:** an existing tool's own verdict, such as KiCad's design-rule check. Trust extends as far as that tool and the problem you gave it.
- **Sourced:** a formula or rule from a cited textbook, standard or datasheet. Trust depends on the source and its range of applicability.
- **Model-only:** logic without an independent source. Its controls show it can fail; they do not establish that its reasoning is correct.

Before a gate's passes count, it must pass a known-good input and reject a known-bad one. That qualification is separate from its basis. **Skipped, crashed and stale checks never count as passes.**

Nopekit also tracks an **empirical falsifier trust score (0–100)** and enforces the method mechanically under `Nope-Schema: 2` (`nopekit candidate` / `nopekit validate` / local `reference-transaction` hook):

- **Cold-start scores & `score_bar`:** falsifiers start by how they were sourced (wrapped external solver = `50`, bundled pack = `45`, from-scratch = `20`), weighed against the project's `score_bar` (default `40`). A passing from-scratch check stays a visible **Gap** (`low-score`) until real physical testing confirms it or a human carries it provisionally. Scores move **only** from post-manufacture physical interviews (`nopekit interview draft|confirm`), never from digital reckoning.
- **4-step falsifier escalation ladder (`E45`):** before writing a from-scratch falsifier, the agent searches bundled packs → GitHub packs → open-source domain solvers and records the search in `coverage/<claim>.json` (`nopekit coverage record`).
- **Verdict-bound scientific visuals (`E46`):** every project-local falsifier must produce a visual directly from its run (a PNG/SVG in `ctx.out_dir` evidence or `@viewgen(evidence_of="<gate>")`). Prefer native figures generated directly by the external solver or scientific library (OpenFOAM/ParaView fields, OpenWInD/SciPy frequency spectra, CalculiX stress contours, KiCad renders, trimesh views) over stylized widgets — visual continuity is secondary; the engineering page is meant to read like a **scientific poster**. Every falsifier visual and measured-vs-limit gauge renders inside the grounding map's claim drawer and boards below.

**Proposers**

The agent itself is the everyday proposer, writing and changing your design. Built-in packs also ship dedicated proposal tools:

| Example | Proposer | Tool and trust |
|---|---|---|
| <img src="docs/img/combos/topology-field-proposal.png" width="360" alt="Top and side views of the SIMP optimizer’s material layout for a drone frame"><br>Find where the material earns its weight | [**topology-simp: 3D topology optimization**](packs/topology-simp/PACK.md)<br>Give it loads, supports, keep-outs and a material budget. SIMP proposes a 3D density field for your model to turn into a part. | **Sourced:** SIMP, density filtering and projection from published methods. Extracted from PETGasus. NumPy, SciPy and Numba; pyamg for larger solves. Its own score is a proposal, never structural proof. |
| <img src="docs/img/packs/pcb-kicad-autoroute-proposal.png" width="320" alt="Autorouted KiCad board proposal"><br>Autoroute, schematic &amp; battery record drafts | [**pcb-kicad: autoroute, schematic &amp; battery drafts**](packs/pcb-kicad/PACK.md)<br>Turn an unrouted KiCad board into a routed candidate (`pcb.autoroute`), draft a schematic from a board (`pcb.schematic_from_board`), or draft battery/power records (`pcb.battery_record_draft`). | **Freerouting** (established autorouter) plus model-only drafters. Outputs are proposals; KiCad gates check the adopted board. Autoroute requires pcbnew, Java and Freerouting. |
| <img src="docs/img/packs/hand-ergonomics.png" width="360" alt="Thumb reach accommodation envelope across a handheld face"><br>Map thumb &amp; finger reach before laying out keys | [**hand-ergonomics: reach envelope**](packs/hand-ergonomics/PACK.md)<br>Maps where each grip's thumb and index finger reach across ANSUR 1988 subjects, counts keys of a given pitch in reach, and gives grip spacing and design ranges. | **Sourced:** ANSUR 1988 per-subject anthropometry. Outputs are proposals; `ergo.digit_reach` and `ergo.layout_agrees` check the adopted layout. |

## External Packs

**A pack can live in its own Git repository.** You can share domain knowledge, wrap another engineering tool, or keep a project's custom checks alongside its design without changing Nopekit itself.

A standalone pack has a `pack.json` manifest, a `PACK.md` explaining its scope, and the gates, proposers, references and test fixtures it needs. Clone it into your project's `.nopekit/packs/<pack-name>/`, or into `~/.nopekit/packs/<pack-name>/` to make it discoverable across projects. `NOPEKIT_PACK_PATH` can point to other directories containing packs.

Then enable it by the name in its manifest:

```sh
nopekit packs list
nopekit packs validate <pack-name>
nopekit packs add <pack-name>
nopekit gate selftest --pack <pack-name>
```

`packs add` enables a discovered pack for the current project; cloning and updating its repository are separate steps. External gates also face mutation checks: Nopekit perturbs values from their known-good inputs to test whether the gates reject violations.

External packs can add specialized falsifiers, such as a product's crash or vibration tests, and proposal tools for domains the built-in packs do not yet cover.

To build your own, ask the agent to use Nopekit's **pack-authoring** skill. The [pack format](docs/PACK_FORMAT.md) defines the interface and the [extension protocol](docs/EXTENSION_PROTOCOL.md) explains how to develop and qualify a new capability.

## Getting Started

### 1. Install Nopekit

Nopekit is one plugin for four agents: the repository root holds a manifest for each
(`.claude-plugin/`, `.codex-plugin/`, `.cursor-plugin/`, `.antigravity-plugin/`), and
they share the same skills and the same end-of-turn hook, which records each round.

**Claude Code.** Ask it:

> Install the Nopekit plugin from `https://github.com/neuman/nopekit` and help me get it ready to use.

Or install it directly with Claude Code's plugin commands:

```text
/plugin marketplace add neuman/nopekit
/plugin install nopekit
```

**Codex.** Codex reads the same marketplace:

```bash
codex plugin marketplace add neuman/nopekit
codex plugin add nopekit@nopekit
```

Codex runs a plugin's hook only after you review and trust it, and asks again after
every update of the plugin. Until you do, rounds are not recorded at the end of a turn;
`nopekit round --commit` records one by hand.

**Cursor.** Clone the plugin into Cursor's local plugins, then restart Cursor:

```bash
git clone --depth 1 https://github.com/neuman/nopekit ~/.cursor/plugins/local/nopekit
```

To update, `git -C ~/.cursor/plugins/local/nopekit pull` and restart. Cursor can also
import the Claude Code plugin; install it one way, not both, or each turn ends with two
rounds.

**Antigravity.** Clone the repository and install it with the Antigravity CLI:

```bash
git clone --depth 1 https://github.com/neuman/nopekit /tmp/nopekit
agy plugin install /tmp/nopekit
```

Or validate a local checkout directly with `agy plugin validate /path/to/nopekit`. Antigravity loads `.antigravity-plugin/plugin.json`, `skills/`, and the root `hooks.json` stop hook automatically.

You'll need Python 3.10 or newer available as `python3`. Nopekit's core has no third-party Python dependencies. Some checks need optional tools or packages; the agent should tell you when one is needed. For mesh checks used in 3D printing and solid-part work, install:

```sh
pip install trimesh numpy
```

### 2. Bring an idea

Open your agent in a project directory and say:

> I want to use Nopekit to design something new. Interview me about the idea, one question at a time. Help me turn what I want into requirements, explore possible designs, set up the project and its checks, and launch the project site so I can understand the design and follow its progress.

You can start with an empty folder, a sketch, existing CAD files or a half-finished design. The agent helps choose the relevant packs and explains any tools they need.

## Using Nopekit Step By Step

You work through this in conversation. The agent operates the tools; the project site lets you follow the work and question its conclusions.

1. **Describe the thing you want.** Say what it does, where it goes and what matters: size, load, price, materials, power or feel. The agent helps make those requirements concrete.
2. **Sign off on the falsifiers before modeling.** Turn requirements into testable claims, walk the 4-step falsifier ladder (`nopekit coverage record`), and review each check's trust score before any geometry is written.
3. **Explore candidates & live visuals.** The agent builds the model or runs a proposer, emits verdict-bound falsifier visuals, records decisions and losing alternatives, and updates the live site (`engineering/` and `marketing/`).
4. **Run checks, lint candidates, and publish.** Gates compare the candidate with its limits; `nopekit candidate` lints commits against `E45` (coverage ladder) and `E46` (falsifier visuals); pushing `main` deploys `site/` via `.github/workflows/pages.yml` so you can review in any browser.
5. **Review what is ready.** The report separates current checks from low-score gaps, assumptions, unresolved claims and physical tests. Changing the design invalidates affected evidence. Each milestone names what must be established before you spend on fabrication.
6. **Build, interview, and update trust scores.** Export reruns the required checks before producing a package. After building and testing, run a post-manufacture interview (`nopekit interview draft|confirm`) to seal physical outcomes and move falsifier trust scores based on reality.

<details>
<summary>Useful commands when you want to inspect the project directly</summary>

| Command | What it tells you or does |
|---|---|
| `nopekit status` | Current claims, falsifier scores and staleness. |
| `nopekit check` | Run the project's gates. |
| `nopekit report` | Readiness and the evidence behind it. |
| `nopekit why <name>` | Why a parameter, claim, requirement or decision is there. |
| `nopekit gap --propose` | Claims whose mechanism has yet to run, plus matching packs and search queries. |
| `nopekit coverage record <id>` | Record a 4-step falsifier ladder search (`coverage/<claim>.json`, `E45`). |
| `nopekit candidate <name>` | Emit a linted candidate commit (`E45`/`E46`, local `reference-transaction` hook). |
| `nopekit validate <repo> ...` | Validate candidate refs against nopekit's schema rules. |
| `nopekit interview draft` | Draft a post-manufacture physical interview (`nopekit interview confirm` seals outcomes and updates scores). |
| `nopekit mark <name> <status>` | Record viewer-agnostic candidate marks in `candidates/marks.json`. |
| `nopekit doctor` | Diagnose the environment, model, records and falsifier visuals. |
| `nopekit site serve --watch --detach` | Open a local server that watches project changes. |
| `nopekit site serve --stop` | Stop the detached server. |
| `nopekit --help` | All commands and options. |

</details>

## More Detail

- [The method](METHOD.md) — the principles Nopekit makes mechanical.
- [Pack format](docs/PACK_FORMAT.md) — gates, proposers, controls and source declarations.
- [Extension protocol](docs/EXTENSION_PROTOCOL.md) — developing new capabilities.
- [Site contract](docs/SITE_CONTRACT.md) — how the site represents designs and evidence.
- [Spine contract](docs/SPINE_CONTRACT.md) — the engine, records and its limits.
- [Origins](docs/ORIGINS.md) — the experience behind the method.
- [Grounding by Falsification paper](grounding_by_falsification.pdf) — the underlying approach.
- [Contributing](CONTRIBUTING.md) — working on Nopekit itself.

## Status and License

Nopekit is an early project. The core engine and bundled packs work, but interfaces may change and the range of supported checks is still growing. Use it, inspect it, fork it, and tell us what breaks.

Licensed under the [Apache License 2.0](LICENSE).
