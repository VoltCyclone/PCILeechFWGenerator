# Changelog

All notable changes to this project are documented here. Versions are
determined by git tags via setuptools-scm; this changelog is generated
from conventional-commit messages by git-cliff.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project follows [Semantic Versioning](https://semver.org/).

## [0.24.13] - 2026-12-23

### Bug Fixes

- Build donors with a 64-bit BAR of 4 GiB or more ([#762](https://github.com/voltcyclone/PCILeechFWGenerator/pull/762)) (704a5fc)
- Catch donor and path mistakes early; name what stopped Vivado ([#761](https://github.com/voltcyclone/PCILeechFWGenerator/pull/761)) (6bf2e91)

### CI/CD

- Run the security audit on Python 3.13 ([#763](https://github.com/voltcyclone/PCILeechFWGenerator/pull/763)) (5767114)

## [0.24.12] - 2026-12-17

### Bug Fixes

- Accept Vivado 2026.1 or newer for the requester startup controller ([#754](https://github.com/voltcyclone/PCILeechFWGenerator/pull/754)) (e7ff1b4)
- Stop early with one clear message on Windows, macOS and WSL ([#752](https://github.com/voltcyclone/PCILeechFWGenerator/pull/752)) (820b517)
- Say why a Vivado run left no usable bitstream ([#753](https://github.com/voltcyclone/PCILeechFWGenerator/pull/753)) (d3e6d21)
- Explain a non-writable build output directory instead of a raw PermissionError ([#751](https://github.com/voltcyclone/PCILeechFWGenerator/pull/751)) (6be2565)

### Documentation

- Release v0.24.12 *(changelog)* (ab0c98b)

### Tests

- Stub the configured capture in the MSI-X live-preload tests ([#750](https://github.com/voltcyclone/PCILeechFWGenerator/pull/750)) (c69dd3d)

## [0.24.11] - 2026-12-12

### Bug Fixes

- Clone the donor DSN, MSI shape and power-on AER state ([#745](https://github.com/voltcyclone/PCILeechFWGenerator/pull/745)) (4926231)

### Documentation

- Release v0.24.11 *(changelog)* (0b475f6)

## [0.24.10] - 2026-12-12

### Documentation

- Release v0.24.10 *(changelog)* (4329621)

### Features

- Tell users when a newer release is out, with the upgrade command for their install ([#744](https://github.com/voltcyclone/PCILeechFWGenerator/pull/744)) (e5ffde0)

## [0.24.9] - 2026-12-11

### Bug Fixes

- Requester policy follows the IP for completion-timeout gaps ([#743](https://github.com/voltcyclone/PCILeechFWGenerator/pull/743)) (d65b792)

### Documentation

- Release v0.24.9 *(changelog)* (71693f9)

## [0.24.8] - 2026-12-11

### Bug Fixes

- Give users guidance or support on build failures, never edit advice ([#742](https://github.com/voltcyclone/PCILeechFWGenerator/pull/742)) (bca5051)

### Documentation

- Release v0.24.8 *(changelog)* (9cf2444)

### Features

- Report the donor's requester bits; name the field a requester gate rejects ([#741](https://github.com/voltcyclone/PCILeechFWGenerator/pull/741)) (81a9817)

## [0.24.7] - 2026-12-10

### Bug Fixes

- Refuse to build without the board submodule; tell pip installs to reinstall ([#740](https://github.com/voltcyclone/PCILeechFWGenerator/pull/740)) (b347c04)

### Documentation

- Release v0.24.7 *(changelog)* (9c96be7)

## [0.24.6] - 2026-12-10

### Documentation

- Release v0.24.6 *(changelog)* (fc27ddb)
- Say the CaptainDMA 75T full-builds; stop pointing users at refused boards ([#739](https://github.com/voltcyclone/PCILeechFWGenerator/pull/739)) (fc280b4)

## [0.24.5] - 2026-12-10

### Documentation

- Release v0.24.5 *(changelog)* (802e20f)

### Features

- Qualify the CaptainDMA 75T for requester startup and CDC ([#738](https://github.com/voltcyclone/PCILeechFWGenerator/pull/738)) (a591949)

## [0.24.4] - 2026-12-10

### Bug Fixes

- Write the MSI-X layout in hex for pcie_7x; refuse boards without qualified CDC at startup ([#737](https://github.com/voltcyclone/PCILeechFWGenerator/pull/737)) (6386451)

### Documentation

- Release v0.24.4 *(changelog)* (13030bd)

## [0.24.3] - 2026-12-10

### Documentation

- Release v0.24.3 *(changelog)* (9dda2c8)

### Features

- Replicate near-critical nets, per-clock slack and CDC rules in reports; clearer flash, Vivado-launch and gate errors ([#736](https://github.com/voltcyclone/PCILeechFWGenerator/pull/736)) (4616804)

## [0.24.2] - 2026-12-09

### Bug Fixes

- Name the failing template, quieter error reports, README rewrite and small release fixes ([#735](https://github.com/voltcyclone/PCILeechFWGenerator/pull/735)) (43edf9b)

### Documentation

- Release v0.24.2 *(changelog)* (2a17d79)

## [0.24.1] - 2026-12-08

### Bug Fixes

- Report why post-build verification refused to publish ([#734](https://github.com/voltcyclone/PCILeechFWGenerator/pull/734)) (37d766c)
- Keep the hard AER off so the extended capability chain doesn't loop ([#733](https://github.com/voltcyclone/PCILeechFWGenerator/pull/733)) (fdc0c2a)

### Documentation

- Release v0.24.1 *(changelog)* (28c88e1)

## [0.24.0] - 2026-12-08

### Documentation

- Release v0.24.0 *(changelog)* (9756649)

### Features

- Emulate RW1C status bits in the shadow config space ([#732](https://github.com/voltcyclone/PCILeechFWGenerator/pull/732)) (ff01041)

## [0.23.2] - 2026-12-08

### Bug Fixes

- Vivado 2026 MSI-X BIR on 64-bit BARs and license lookup under sudo ([#731](https://github.com/voltcyclone/PCILeechFWGenerator/pull/731)) (a56789d)

### Documentation

- Release v0.23.2 *(changelog)* (f069524)

### Other

- Update README.md (10212a1)

## [0.23.1] - 2026-12-07

### Bug Fixes

- Give up on a success report after 2 seconds ([#724](https://github.com/voltcyclone/PCILeechFWGenerator/pull/724)) (4c65464)

### Documentation

- Release v0.23.1 *(changelog)* (c166419)

## [0.23.0] - 2026-12-06

### Documentation

- Release v0.23.0 *(changelog)* (3db5e8a)

### Features

- Report successful builds and explain capture address mismatches ([#723](https://github.com/voltcyclone/PCILeechFWGenerator/pull/723)) (596bdac)

## [0.22.0] - 2026-12-06

### Documentation

- Release v0.22.0 *(changelog)* (7b01ebb)

### Features

- Send Vivado build diagnostics in error reports, on by default ([#722](https://github.com/voltcyclone/PCILeechFWGenerator/pull/722)) (0737ac7)

## [0.21.2] - 2026-12-05

### Documentation

- Release v0.21.2 *(changelog)* (1d68c4b)
- Replace internal AI notes with customer-facing docs ([#721](https://github.com/voltcyclone/PCILeechFWGenerator/pull/721)) (b35ef95)

## [0.21.1] - 2026-12-05

### Bug Fixes

- Stop the donor IP override from making working builds look failed ([#720](https://github.com/voltcyclone/PCILeechFWGenerator/pull/720)) (8235050)

### Documentation

- Release v0.21.1 *(changelog)* (2c4e27b)

## [0.21.0] - 2026-12-05

### Documentation

- Release v0.21.0 *(changelog)* (96e3258)
- Record open host-collection and device-table findings *(development)* (ffcc399)

### Features

- Opt-in error reports and pinned board files in container builds ([#719](https://github.com/voltcyclone/PCILeechFWGenerator/pull/719)) (18ff7cc)

## [0.20.4] - 2026-12-04

### Bug Fixes

- Let --host-collect-only reuse a valid existing capture ([#717](https://github.com/voltcyclone/PCILeechFWGenerator/pull/717)) (2b5c806)
- Stop blocklisting real donor cards (RTL8168, I210, NVIDIA, NVMe) ([#715](https://github.com/voltcyclone/PCILeechFWGenerator/pull/715)) (e506cd0)
- Make container-mode error actionable for pip installs ([#716](https://github.com/voltcyclone/PCILeechFWGenerator/pull/716)) (18fa071)
- Unify TUI build-start eligibility and make Config panel scrollable ([#718](https://github.com/voltcyclone/PCILeechFWGenerator/pull/718)) (2c3aafa)

### Dependencies

- :arrow_up:(deps): Bump github/codeql-action/upload-sarif ([#712](https://github.com/voltcyclone/PCILeechFWGenerator/pull/712)) (d4a1bc9)
- :arrow_up:(deps): Update tox requirement from >=4.53.0 to >=4.67.16 ([#714](https://github.com/voltcyclone/PCILeechFWGenerator/pull/714)) (539afed)

### Documentation

- Release v0.20.4 *(changelog)* (d391549)

## [0.20.3] - 2026-11-29

### Bug Fixes

- Don't emit a Bar5_64bit override that the 7-series IP lacks ([#708](https://github.com/voltcyclone/PCILeechFWGenerator/pull/708)) (632dc2a)

### Documentation

- Release v0.20.3 *(changelog)* (45acdb5)

### Features

- Warn instead of abort on unrepresentable completion-timeout bits ([#709](https://github.com/voltcyclone/PCILeechFWGenerator/pull/709)) (19f6396)

## [0.20.2] - 2026-11-29

### Bug Fixes

- TUI donor selection, config scrolling, container context, partial captures ([#707](https://github.com/voltcyclone/PCILeechFWGenerator/pull/707)) (572dbd7)

### Documentation

- Release v0.20.2 *(changelog)* (f776cd2)

## [0.20.1] - 2026-11-28

### Bug Fixes

- Round sub-4 KiB served memory BARs up to 4 KiB ([#706](https://github.com/voltcyclone/PCILeechFWGenerator/pull/706)) (4bd3cf4)

### Dependencies

- :arrow_up:(deps): update pyfakefs requirement from >=6.2.0 to >=6.3.2 ([#693](https://github.com/voltcyclone/PCILeechFWGenerator/pull/693)) (45c9691)
- :arrow_up:(deps): Update pytest-benchmark requirement ([#695](https://github.com/voltcyclone/PCILeechFWGenerator/pull/695)) (605413b)
- :arrow_up:(deps): Update coverage requirement from >=7.16.2 to >=7.17.3 ([#696](https://github.com/voltcyclone/PCILeechFWGenerator/pull/696)) (2f683b0)
- :arrow_up:(deps): Bump ubuntu from 24.04 to 26.04 ([#699](https://github.com/voltcyclone/PCILeechFWGenerator/pull/699)) (fbc4aef)
- :arrow_up:(deps): Bump actions/setup-python from 6.3.0 to 7.1.0 ([#700](https://github.com/voltcyclone/PCILeechFWGenerator/pull/700)) (8ae335f)
- :arrow_up:(deps): Bump actions/labeler from 6.2.0 to 7.0.0 ([#701](https://github.com/voltcyclone/PCILeechFWGenerator/pull/701)) (123f789)
- :arrow_up:(deps): Bump actions/stale from 10.4.0 to 11.0.0 ([#702](https://github.com/voltcyclone/PCILeechFWGenerator/pull/702)) (066129a)

### Documentation

- Release v0.20.1 *(changelog)* (cce5c83)

### Maintenance

- Untrack personal env files and gitignore them ([#703](https://github.com/voltcyclone/PCILeechFWGenerator/pull/703)) (741f40f)
- Bump site submodule for v0.20.0 docs; fix module path in CLAUDE.md (3ae4bb0)

## [0.20.0] - 2026-11-20

### Features

- MSI-X serving, requester tracking and gated real-donor builds ([#698](https://github.com/voltcyclone/PCILeechFWGenerator/pull/698)) (5d6f45d)
- Add CaptainDMA M2 100T support ([#690](https://github.com/voltcyclone/PCILeechFWGenerator/pull/690)) *(boards)* (71ad6b7)

### Maintenance

- Bump wiki submodule to the VoltCyclone link fix (0c2dcd9)
- Bump voltcyclone-fpga to upstream sync (5a1314c) ([#691](https://github.com/voltcyclone/PCILeechFWGenerator/pull/691)) *(submodule)* (f602639)

## [0.19.4] - 2026-11-03

### Bug Fixes

- Harden MSI-X sidecar handling and use raw donor subsystem IDs ([#682](https://github.com/voltcyclone/PCILeechFWGenerator/pull/682)) ([#689](https://github.com/voltcyclone/PCILeechFWGenerator/pull/689)) (ca63c0f)

## [0.19.3] - 2026-11-03

### Bug Fixes

- Clone donor Status register; make installed CLI runnable from any directory ([#688](https://github.com/voltcyclone/PCILeechFWGenerator/pull/688)) (d312107)

## [0.19.2] - 2026-11-03

### Bug Fixes

- Terminate standard capability chain at PCIe; drop malformed standard-space AER ([#687](https://github.com/voltcyclone/PCILeechFWGenerator/pull/687)) (91de339)

## [0.19.1] - 2026-11-03

### Bug Fixes

- Correct standard-header capability list in cfgspace COE ([#686](https://github.com/voltcyclone/PCILeechFWGenerator/pull/686)) (9994e25)

## [0.19.0] - 2026-11-03

### Bug Fixes

- Clone donor PCIe extended config space into COE ([#681](https://github.com/voltcyclone/PCILeechFWGenerator/pull/681)) (09d6421)

### Dependencies

- :arrow_up:(deps): update pytest-benchmark requirement ([#658](https://github.com/voltcyclone/PCILeechFWGenerator/pull/658)) (18ba9e7)
- :arrow_up:(deps): bump codecov/codecov-action from 7.0.0 to 7.1.1 ([#667](https://github.com/voltcyclone/PCILeechFWGenerator/pull/667)) (c894b46)
- :arrow_up:(deps): update coverage requirement from >=7.16.0 to >=7.16.2 ([#670](https://github.com/voltcyclone/PCILeechFWGenerator/pull/670)) (f838c56)
- :arrow_up:(deps): update coverage requirement from >=7.15.0 to >=7.16.0 ([#663](https://github.com/voltcyclone/PCILeechFWGenerator/pull/663)) (5770787)
- :arrow_up:(deps): bump actions/checkout from 6 to 7 ([#637](https://github.com/voltcyclone/PCILeechFWGenerator/pull/637)) (2fe42a4)
- :arrow_up:(deps): bump actions/cache from 5 to 6 ([#639](https://github.com/voltcyclone/PCILeechFWGenerator/pull/639)) (1b6720e)
- :arrow_up:(deps): Update memory-profiler requirement ([#598](https://github.com/voltcyclone/PCILeechFWGenerator/pull/598)) (30ad837)
- :arrow_up:(deps): update coverage requirement from >=7.14.2 to >=7.15.0 ([#642](https://github.com/voltcyclone/PCILeechFWGenerator/pull/642)) (926d5b9)
- :arrow_up:(deps): update coverage requirement from >=7.14.1 to >=7.14.2 ([#638](https://github.com/voltcyclone/PCILeechFWGenerator/pull/638)) (1e43b41)

### Other

- Offline capture workflow: land #675–#677 with review fixes, host lock and risk acceptance ([#683](https://github.com/voltcyclone/PCILeechFWGenerator/pull/683)) (f3a2fa5)

## [0.18.0] - 2026-06-19

### Dependencies

- :arrow_up:(deps): bump codecov/codecov-action from 6.0.1 to 7.0.0 ([#632](https://github.com/voltcyclone/PCILeechFWGenerator/pull/632)) (a79a32d)
- :arrow_up:(deps): update coverage requirement from >=7.14.0 to >=7.14.1 ([#628](https://github.com/voltcyclone/PCILeechFWGenerator/pull/628)) (253c564)

### Maintenance

- Bump docs site submodule (shared R2 logo) (9de7c3d)

### Other

- Harden donor-ID validation, fix BAR/template bugs, and clean up tests ([#636](https://github.com/voltcyclone/PCILeechFWGenerator/pull/636)) (eee791d)

## [0.17.0] - 2026-06-08

### Bug Fixes

- Fail build when donor IDs missing instead of silent Xilinx-default firmware ([#634](https://github.com/voltcyclone/PCILeechFWGenerator/pull/634)) (6a68c73)

## [0.17.0-beta.1] - 2026-06-02

### Bug Fixes

- Address CodeQL/AI quality findings ([#627](https://github.com/voltcyclone/PCILeechFWGenerator/pull/627)) (0ca2f92)

### Dependencies

- :arrow_up:(deps): Bump codecov/codecov-action from 6.0.0 to 6.0.1 ([#614](https://github.com/voltcyclone/PCILeechFWGenerator/pull/614)) (f93d693)
- :arrow_up:(deps): Update pytest-benchmark requirement ([#595](https://github.com/voltcyclone/PCILeechFWGenerator/pull/595)) (ffdb675)

### Features

- Serve donor register BAR at its real PCI index ([#613](https://github.com/voltcyclone/PCILeechFWGenerator/pull/613)) ([#630](https://github.com/voltcyclone/PCILeechFWGenerator/pull/630)) *(bar)* (4e80815)

## [0.16.0] - 2026-05-29

### Bug Fixes

- Patch XCI baseline with donor IDs before Vivado opens project ([#622](https://github.com/voltcyclone/PCILeechFWGenerator/pull/622)) ([#624](https://github.com/voltcyclone/PCILeechFWGenerator/pull/624)) *(vivado)* (1cc68cf)
- Parse PCI IDs as hex + propagate subsystem IDs (#620, #621) ([#623](https://github.com/voltcyclone/PCILeechFWGenerator/pull/623)) *(donor)* (a06b254)
- Discover .xdc constraints under src/ ([#616](https://github.com/voltcyclone/PCILeechFWGenerator/pull/616)) ([#618](https://github.com/voltcyclone/PCILeechFWGenerator/pull/618)) *(template-discovery)* (53cb7eb)
- Pass config space as hex string to MSI-X parser ([#612](https://github.com/voltcyclone/PCILeechFWGenerator/pull/612)) ([#617](https://github.com/voltcyclone/PCILeechFWGenerator/pull/617)) *(host-collect)* (bdc044e)

### Documentation

- Remove internal issue-593 planning doc *(plans)* (c0caa7f)

### Features

- Patch XML-format XCI files with donor IDs (#622 follow-up) ([#625](https://github.com/voltcyclone/PCILeechFWGenerator/pull/625)) *(vivado)* (9bf34fd)

### Other

- Fix/xci xml donor ids ([#626](https://github.com/voltcyclone/PCILeechFWGenerator/pull/626)) (a730f72)
- TUI correctness pass — 14 bug fixes (T1–T14) ([#609](https://github.com/voltcyclone/PCILeechFWGenerator/pull/609)) (d11bcd3)

### Tests

- Force Textual headless driver so App tests run without tty (CI fix) ([#619](https://github.com/voltcyclone/PCILeechFWGenerator/pull/619)) *(tui)* (869c522)

## [0.16.0-beta.1] - 2026-05-18

### Dependencies

- :arrow_up:(deps): Bump actions/dependency-review-action from 4 to 5 ([#601](https://github.com/voltcyclone/PCILeechFWGenerator/pull/601)) (fd9a717)
- :arrow_up:(deps): Update cryptography requirement ([#603](https://github.com/voltcyclone/PCILeechFWGenerator/pull/603)) (d7d010a)
- :arrow_up:(deps): Update coverage requirement from >=7.13.5 to >=7.14.0 ([#604](https://github.com/voltcyclone/PCILeechFWGenerator/pull/604)) (79e4b86)

### Maintenance

- OSS community hygiene + Claude Code setup ([#607](https://github.com/voltcyclone/PCILeechFWGenerator/pull/607)) (44204d1)

### Other

- OSS hygiene + PCIe IP donor override (full 8-gap closure) ([#608](https://github.com/voltcyclone/PCILeechFWGenerator/pull/608)) (b4b0f2e)

## [0.15.4] - 2026-05-12

### Other

- Clean up lint findings and harden subprocess usage ([#605](https://github.com/voltcyclone/PCILeechFWGenerator/pull/605)) (8bf9464)

## [0.15.3] - 2026-05-12

### Bug Fixes

- Wipe stale Vivado state before each build *(build)* (5770fba)

## [0.15.2] - 2026-05-05

### Bug Fixes

- Donor IDs in FIFO + IP CONFIG; unblock 75t484_x1 synthesis ([#593](https://github.com/voltcyclone/PCILeechFWGenerator/pull/593)) ([#600](https://github.com/voltcyclone/PCILeechFWGenerator/pull/600)) (26617ee)

### Dependencies

- :arrow_up:(deps): Update cryptography requirement ([#590](https://github.com/voltcyclone/PCILeechFWGenerator/pull/590)) (9aeda91)
- :arrow_up:(deps): Update requests requirement from >=2.31.0 to >=2.33.1 ([#586](https://github.com/voltcyclone/PCILeechFWGenerator/pull/586)) (adeff27)
- :arrow_up:(deps): Update tox requirement from >=4.0.0 to >=4.53.0 ([#588](https://github.com/voltcyclone/PCILeechFWGenerator/pull/588)) (0b07361)
- :arrow_up:(deps): Update testcontainers requirement ([#587](https://github.com/voltcyclone/PCILeechFWGenerator/pull/587)) (cfc9ec2)
- :arrow_up:(deps): Update sphinx-rtd-theme requirement ([#585](https://github.com/voltcyclone/PCILeechFWGenerator/pull/585)) (ba08b67)
- :arrow_up:(deps): Update paramiko requirement from >=3.0.0 to >=4.0.0 ([#583](https://github.com/voltcyclone/PCILeechFWGenerator/pull/583)) (e6de9ca)
- :arrow_up:(deps): Update pytest-timeout requirement ([#584](https://github.com/voltcyclone/PCILeechFWGenerator/pull/584)) (6f483ba)
- :arrow_up:(deps): Update freezegun requirement from >=1.2.0 to >=1.5.5 ([#582](https://github.com/voltcyclone/PCILeechFWGenerator/pull/582)) (b9ea1a4)
- :arrow_up:(deps): Update pyfakefs requirement from >=5.2.0 to >=6.2.0 ([#591](https://github.com/voltcyclone/PCILeechFWGenerator/pull/591)) (8d70a23)
- :arrow_up:(deps): Update coverage requirement from >=7.0.0 to >=7.13.5 ([#589](https://github.com/voltcyclone/PCILeechFWGenerator/pull/589)) (241d20a)
- :arrow_up:(deps): Bump codecov/codecov-action from 5.5.3 to 6.0.0 ([#573](https://github.com/voltcyclone/PCILeechFWGenerator/pull/573)) (6f488eb)

## [0.15.1] - 2026-04-28

### Bug Fixes

- Stop overwriting board-correct sources with cross-board variants ([#581](https://github.com/voltcyclone/PCILeechFWGenerator/pull/581)) (82df493)

## [0.15.0] - 2026-04-25

### Dependencies

- :arrow_up:(deps): Bump softprops/action-gh-release from 2 to 3 ([#577](https://github.com/voltcyclone/PCILeechFWGenerator/pull/577)) (601d594)
- :arrow_up:(deps): Bump actions/github-script from 8 to 9 ([#578](https://github.com/voltcyclone/PCILeechFWGenerator/pull/578)) (f00923c)

### Documentation

- Release v0.15.0 *(changelog)* (7456296)

### Other

- Comprehensive cleanup: review fixes, rename, pipelines, docs ([#580](https://github.com/voltcyclone/PCILeechFWGenerator/pull/580)) (b8d5bd1)

## [0.14.15] - 2026-03-31

### Bug Fixes

- Fixes ([#574](https://github.com/voltcyclone/PCILeechFWGenerator/pull/574)) (1e01b65)

### Dependencies

- :arrow_up:(deps): Bump codecov/codecov-action from 5.5.2 to 5.5.3 ([#570](https://github.com/voltcyclone/PCILeechFWGenerator/pull/570)) (219fe2b)
- :arrow_up:(deps): Bump actions/upload-artifact from 6 to 7 ([#564](https://github.com/voltcyclone/PCILeechFWGenerator/pull/564)) (9cab590)
- :arrow_up:(deps): Bump actions/download-artifact from 7 to 8 ([#565](https://github.com/voltcyclone/PCILeechFWGenerator/pull/565)) (f1e1459)
- :arrow_up:(deps): Bump actions/attest-build-provenance from 3 to 4 ([#566](https://github.com/voltcyclone/PCILeechFWGenerator/pull/566)) (2acad1a)

## [0.14.14] - 2026-03-16

### Bug Fixes

- Fixes ([#569](https://github.com/voltcyclone/PCILeechFWGenerator/pull/569)) (fc16c08)

## [0.14.13] - 2026-03-03

### Other

- Clean comments (2abbba0)

## [0.14.13-beta.2] - 2026-03-01

### Other

- Fix for ([#562](https://github.com/voltcyclone/PCILeechFWGenerator/pull/562)) (70e555a)

## [0.14.13-beta.1] - 2026-02-28

### Other

- 2 bugfixes ([#558](https://github.com/voltcyclone/PCILeechFWGenerator/pull/558)) (309c1b7)

## [0.14.12] - 2026-02-27

### Dependencies

- :arrow_up:(deps): Bump DataDog/datadog-static-analyzer-github-action ([#551](https://github.com/voltcyclone/PCILeechFWGenerator/pull/551)) (b129ab0)

### Other

- More container fixes, board selection ([#555](https://github.com/voltcyclone/PCILeechFWGenerator/pull/555)) (4347458)

## [0.14.10-beta.1] - 2026-01-20

### Other

- Wrong pip command ([#547](https://github.com/voltcyclone/PCILeechFWGenerator/pull/547)) (bd794f6)

## [0.14.9] - 2026-01-20

### Other

- Repair some pain points ([#546](https://github.com/voltcyclone/PCILeechFWGenerator/pull/546)) (bf8ceab)
- Remove unused imports and normalize import formatting ([#543](https://github.com/voltcyclone/PCILeechFWGenerator/pull/543)) (691edd3)

## [0.14.8] - 2026-01-17

### Other

- Fix overlay realism and anti-fingerprinting vulnerabilities ([#540](https://github.com/voltcyclone/PCILeechFWGenerator/pull/540)) (2490b61)

## [0.14.7] - 2026-01-15

### Other

- Re import bugfix ([#537](https://github.com/voltcyclone/PCILeechFWGenerator/pull/537)) (7978d3d)

## [0.14.6] - 2026-01-13

### Other

- Fix src import paths ([#535](https://github.com/voltcyclone/PCILeechFWGenerator/pull/535)) (290ec53)

## [0.14.5] - 2026-01-13

### Other

- Fix svh handling ([#534](https://github.com/voltcyclone/PCILeechFWGenerator/pull/534)) (a1b2cd3)

## [0.14.4] - 2026-01-07

### Other

- 528 bug device id and vendor id not being updated ([#530](https://github.com/voltcyclone/PCILeechFWGenerator/pull/530)) (d22f1ac)

## [0.14.3-beta.8] - 2026-01-03

### Other

- 524 bug 0143b7 ([#525](https://github.com/voltcyclone/PCILeechFWGenerator/pull/525)) (578dcf4)

## [0.14.3-beta.7] - 2025-12-31

### Dependencies

- :arrow_up:(deps): Bump actions/stale from 5 to 10 ([#518](https://github.com/voltcyclone/PCILeechFWGenerator/pull/518)) (bc24a18)
- :arrow_up:(deps): Bump actions/labeler from 4 to 6 ([#519](https://github.com/voltcyclone/PCILeechFWGenerator/pull/519)) (d1b89fe)

### Other

- Feat/tlp emulation ([#523](https://github.com/voltcyclone/PCILeechFWGenerator/pull/523)) (888e252)
- Potential fixes for 4 code quality findings ([#521](https://github.com/voltcyclone/PCILeechFWGenerator/pull/521)) (4c2a508)

## [0.14.3-beta.6] - 2025-12-29

### Bug Fixes

- Fix ([#520](https://github.com/voltcyclone/PCILeechFWGenerator/pull/520)) (82a32ac)

## [0.14.3-beta.5] - 2025-12-28

### Dependencies

- :arrow_up:(deps): Bump codecov/codecov-action from 5.5.1 to 5.5.2 ([#507](https://github.com/voltcyclone/PCILeechFWGenerator/pull/507)) (5930bdf)
- :arrow_up:(deps): Bump actions/upload-artifact from 5 to 6 ([#508](https://github.com/voltcyclone/PCILeechFWGenerator/pull/508)) (3f1a3ff)

### Other

- 514 bug v143 ([#515](https://github.com/voltcyclone/PCILeechFWGenerator/pull/515)) (6177878)
- Add GitHub Actions workflow for labeling PRs (ba9da11)
- Add stale.yml workflow to manage inactive issues and PRs (854aa34)

## [0.14.3-beta.2] - 2025-12-27

### Dependencies

- :arrow_up:(deps): Bump actions/download-artifact from 6 to 7 ([#509](https://github.com/voltcyclone/PCILeechFWGenerator/pull/509)) (5c6f2bd)
- :arrow_up:(deps): Bump actions/cache from 4 to 5 ([#510](https://github.com/voltcyclone/PCILeechFWGenerator/pull/510)) (037cdfc)

### Other

- 511 bug 0143 ([#513](https://github.com/voltcyclone/PCILeechFWGenerator/pull/513)) (84a538c)
- Fix for Wrong number of arguments in a call ([#505](https://github.com/voltcyclone/PCILeechFWGenerator/pull/505)) (00d7347)

## [0.14.3-beta.1] - 2025-12-15

### Bug Fixes

- Fix version (0bbe7b7)
- Fix defaults (81e97d4)

## [0.14.2] - 2025-12-14

### Other

- Copy to typo ([#502](https://github.com/voltcyclone/PCILeechFWGenerator/pull/502)) (60299cf)

## [0.14.2-beta.3] - 2025-12-10

### Other

-  (516e640)
- Container run fix ([#495](https://github.com/voltcyclone/PCILeechFWGenerator/pull/495)) (98b061d)
- Better pod logs and host context handling args ([#493](https://github.com/voltcyclone/PCILeechFWGenerator/pull/493)) (cc66aea)

## [0.14.1] - 2025-12-06

### Dependencies

- :arrow_up:(deps): Bump actions/checkout from 5 to 6 ([#489](https://github.com/voltcyclone/PCILeechFWGenerator/pull/489)) (e253286)
- :arrow_up:(deps): Bump actions/download-artifact from 5 to 6 ([#447](https://github.com/voltcyclone/PCILeechFWGenerator/pull/447)) (389f202)

### Other

- 480 bug 0141 beta15 ([#491](https://github.com/voltcyclone/PCILeechFWGenerator/pull/491)) (c9c12ca)
- Add defensive checks to prevent KeyError in MSI-X table size access ([#475](https://github.com/voltcyclone/PCILeechFWGenerator/pull/475)) (f7b4108)
- 480 bug 0141 beta15 ([#482](https://github.com/voltcyclone/PCILeechFWGenerator/pull/482)) (a53c98e)
- Refactor board path retrieval from RepoManager ([#478](https://github.com/voltcyclone/PCILeechFWGenerator/pull/478)) (0960524)
- Refactor MSIX module organization, extract test constants, and apply code quality fixes ([#473](https://github.com/voltcyclone/PCILeechFWGenerator/pull/473)) (0b5e9ba)
- 464 device tp link gigabit pcie network adapter ([#472](https://github.com/voltcyclone/PCILeechFWGenerator/pull/472)) (63f809b)
- Add default Cleanthat configuration ([#466](https://github.com/voltcyclone/PCILeechFWGenerator/pull/466)) (53cc842)
- Re-add iommu in container and fix context handling ([#462](https://github.com/voltcyclone/PCILeechFWGenerator/pull/462)) (6194261)

## [0.14.1-beta.1] - 2025-11-03

### Bug Fixes

- Fix rebind (34cbc3c)

### Dependencies

- :arrow_up:(deps): Bump actions/attest-build-provenance from 1 to 3 ([#457](https://github.com/voltcyclone/PCILeechFWGenerator/pull/457)) (3b89d5b)

## [0.14.0] - 2025-11-02

### Dependencies

- :arrow_up:(deps): Bump github/codeql-action from 3 to 4 ([#456](https://github.com/voltcyclone/PCILeechFWGenerator/pull/456)) (c2e762e)

### Other

- Fix MSIXData _asdict AttributeError by using dataclasses.asdict ([#459](https://github.com/voltcyclone/PCILeechFWGenerator/pull/459)) (5a6cb97)

## [0.14.0-beta.16] - 2025-11-01

### Bug Fixes

- Update site submodule to valid remote commit (01aafd6) (a077fbd)

### Dependencies

- :arrow_up:(deps): Bump DataDog/datadog-static-analyzer-github-action ([#448](https://github.com/voltcyclone/PCILeechFWGenerator/pull/448)) (20578ad)
- :arrow_up:(deps): Bump actions/upload-artifact from 4 to 5 ([#449](https://github.com/voltcyclone/PCILeechFWGenerator/pull/449)) (3970bd1)

### Other

- 450 bug 0140b9 ([#455](https://github.com/voltcyclone/PCILeechFWGenerator/pull/455)) (a897100)
- 444 bug v0140 beta1 ([#446](https://github.com/voltcyclone/PCILeechFWGenerator/pull/446)) (687ff11)
- Git refactor ([#443](https://github.com/voltcyclone/PCILeechFWGenerator/pull/443)) (ba96d18)

## [0.13.41] - 2025-10-20

### Other

- Context fixes ([#440](https://github.com/voltcyclone/PCILeechFWGenerator/pull/440)) (93bd703)

## [0.13.40] - 2025-10-20

### Bug Fixes

- Fix toml ([#438](https://github.com/voltcyclone/PCILeechFWGenerator/pull/438)) (0c79176)

### Other

- 436 bug 01340b2 ([#437](https://github.com/voltcyclone/PCILeechFWGenerator/pull/437)) (66e94a5)
- 433 bug v01339 ([#434](https://github.com/voltcyclone/PCILeechFWGenerator/pull/434)) (ea9525c)

## [0.13.39] - 2025-10-19

### Other

- Coe fix ([#432](https://github.com/voltcyclone/PCILeechFWGenerator/pull/432)) (95da9d4)

## [0.13.38] - 2025-10-17

### Dependencies

- :arrow_up:(deps): Bump actions/setup-python from 5 to 6 ([#412](https://github.com/voltcyclone/PCILeechFWGenerator/pull/412)) (5ec0fae)
- :arrow_up:(deps): Bump github/codeql-action from 3 to 4 ([#421](https://github.com/voltcyclone/PCILeechFWGenerator/pull/421)) (3783e57)

### Other

- 416 bug 01337 ([#425](https://github.com/voltcyclone/PCILeechFWGenerator/pull/425)) (51441a9)
- More dynamic tlp and bar handling ([#417](https://github.com/voltcyclone/PCILeechFWGenerator/pull/417)) (479e2fc)

## [0.13.37] - 2025-10-02

### Other

- Sv file pathing ([#415](https://github.com/voltcyclone/PCILeechFWGenerator/pull/415)) (eaa3c70)

## [0.13.36] - 2025-09-30

### Bug Fixes

- Fix nettype warning and pcileech_tlps128_cfgspace_shadow ([#413](https://github.com/voltcyclone/PCILeechFWGenerator/pull/413)) (5071d5b)

### Other

- Unit tests ([#410](https://github.com/voltcyclone/PCILeechFWGenerator/pull/410)) (5d4c71d)

## [0.13.35] - 2025-09-26

### Other

- 408 bug 01334 ([#409](https://github.com/voltcyclone/PCILeechFWGenerator/pull/409)) (f6c394b)

## [0.13.34] - 2025-09-25

### Other

- Bugfix ([#407](https://github.com/voltcyclone/PCILeechFWGenerator/pull/407)) (fa0cf2c)

## [0.13.33] - 2025-09-24

### Other

- 402 bug 01330 ([#405](https://github.com/voltcyclone/PCILeechFWGenerator/pull/405)) (4fedfb8)

## [0.13.32] - 2025-09-23

### Other

- Only bump for pypi (c34f1f3)

## [0.13.31] - 2025-09-23

### Bug Fixes

- Fixes ([#403](https://github.com/voltcyclone/PCILeechFWGenerator/pull/403)) (def2c13)

### Other

- 399 bug 01329 ([#401](https://github.com/voltcyclone/PCILeechFWGenerator/pull/401)) (9923a79)

## [0.13.30] - 2025-09-23

### Bug Fixes

- Fix ([#400](https://github.com/voltcyclone/PCILeechFWGenerator/pull/400)) (1155560)
- Fix part regression ([#396](https://github.com/voltcyclone/PCILeechFWGenerator/pull/396)) (d094c65)

### Other

- 397 bug 01328 ([#398](https://github.com/voltcyclone/PCILeechFWGenerator/pull/398)) (dcc156f)

## [0.13.27] - 2025-09-22

### Other

- 393 bug 01326 ([#394](https://github.com/voltcyclone/PCILeechFWGenerator/pull/394)) (f1aa882)

## [0.13.26] - 2025-09-22

### Other

- Bugfix and nicer logs ([#392](https://github.com/voltcyclone/PCILeechFWGenerator/pull/392)) (e7cb2f3)

## [0.13.25] - 2025-09-20

### Dependencies

- :arrow_up:(deps): Bump actions/checkout from 4 to 5 ([#290](https://github.com/voltcyclone/PCILeechFWGenerator/pull/290)) (69ecd52)

### Other

- Bump vers (e1d0d2c)
- 389 bug 01324 ([#390](https://github.com/voltcyclone/PCILeechFWGenerator/pull/390)) (3866411)
- Add missing module ([#388](https://github.com/voltcyclone/PCILeechFWGenerator/pull/388)) (9562e7d)

## [0.13.23] - 2025-09-17

### Bug Fixes

- Fix and isort ([#382](https://github.com/voltcyclone/PCILeechFWGenerator/pull/382)) (ec360a6)
- Fix and isort ([#381](https://github.com/voltcyclone/PCILeechFWGenerator/pull/381)) (97bab94)

### Other

- 384 bug build failed no configuration space data available in template context ([#385](https://github.com/voltcyclone/PCILeechFWGenerator/pull/385)) (0764b55)
- Pcileech cleanup and unit test improvement ([#383](https://github.com/voltcyclone/PCILeechFWGenerator/pull/383)) (47028c2)
- Bump vers (7f5244b)

## [0.13.20] - 2025-09-12

### Dependencies

- :arrow_up:(deps): Bump codecov/codecov-action from 4 to 5 ([#324](https://github.com/voltcyclone/PCILeechFWGenerator/pull/324)) (c133af9)
- :arrow_up:(deps): Bump actions/github-script from 7 to 8 ([#369](https://github.com/voltcyclone/PCILeechFWGenerator/pull/369)) (bba59e3)
- :arrow_up:(deps): Bump actions/setup-python from 5 to 6 ([#370](https://github.com/voltcyclone/PCILeechFWGenerator/pull/370)) (7be9fd0)

### Other

- 375 bug 01319 ([#376](https://github.com/voltcyclone/PCILeechFWGenerator/pull/376)) (35b32dc)
- Bump version (ed9b828)
- Allow visible register changes ([#374](https://github.com/voltcyclone/PCILeechFWGenerator/pull/374)) (4ab9480)
- 371 bug newst version - fix ([#373](https://github.com/voltcyclone/PCILeechFWGenerator/pull/373)) (36b102f)

## [0.13.17] - 2025-09-08

### Other

- Missing device id in template ([#368](https://github.com/voltcyclone/PCILeechFWGenerator/pull/368)) (d3b1f27)

## [0.13.16] - 2025-09-06

### Other

- Clean generator code ([#365](https://github.com/voltcyclone/PCILeechFWGenerator/pull/365)) (03a4f1a)
- Improve error injection and add pc control feature ([#362](https://github.com/voltcyclone/PCILeechFWGenerator/pull/362)) (ad4d834)
- Default on ([#361](https://github.com/voltcyclone/PCILeechFWGenerator/pull/361)) (22a13ad)
- Generate BAR entrophy ([#360](https://github.com/voltcyclone/PCILeechFWGenerator/pull/360)) (5f34ade)

## [0.13.15] - 2025-09-06

### Other

- Relax vifo rechecks ([#359](https://github.com/voltcyclone/PCILeechFWGenerator/pull/359)) (b21d68b)

## [0.13.14] - 2025-09-06

### Bug Fixes

- Fixes ([#341](https://github.com/voltcyclone/PCILeechFWGenerator/pull/341)) (3e69464)

### Other

- Improve msix context (fixes 344) ([#356](https://github.com/voltcyclone/PCILeechFWGenerator/pull/356)) (c0efce3)

## [0.13.13] - 2025-09-05

### Other

- Adv. power, msix enforcement back on, error handling etc ([#339](https://github.com/voltcyclone/PCILeechFWGenerator/pull/339)) (a267678)

## [0.13.12] - 2025-09-04

### Other

- Bump vers (e461c0e)
- Fix msix recollection (d7528f6)

## [0.13.11] - 2025-09-04

### Other

- Bump vers (a37a278)
- Bump vers (b5b82ae)

## [0.13.10] - 2025-09-04

### Other

- Add slice reader ([#333](https://github.com/voltcyclone/PCILeechFWGenerator/pull/333)) (9ad0d3f)

## [0.13.9] - 2025-09-04

### Bug Fixes

- Fix i/o port handling ([#332](https://github.com/voltcyclone/PCILeechFWGenerator/pull/332)) (8ba544e)

### Dependencies

- :arrow_up:(deps): Bump actions/ai-inference from 1 to 2 ([#291](https://github.com/voltcyclone/PCILeechFWGenerator/pull/291)) (c7fb0a6)
- :arrow_up:(deps): Bump actions/download-artifact from 4 to 5 ([#325](https://github.com/voltcyclone/PCILeechFWGenerator/pull/325)) (355c4a0)

### Other

- Bump version (31560d4)
- Fix msix context ([#329](https://github.com/voltcyclone/PCILeechFWGenerator/pull/329)) (9618fab)

## [0.13.8] - 2025-08-24

### Other

- Add msix properly ([#320](https://github.com/voltcyclone/PCILeechFWGenerator/pull/320)) (ab40acb)

## [0.13.7] - 2025-08-23

### Other

- Missing commit ([#317](https://github.com/voltcyclone/PCILeechFWGenerator/pull/317)) (2cb0a31)

## [0.13.6] - 2025-08-22

### Other

- Fix dict validation ([#314](https://github.com/voltcyclone/PCILeechFWGenerator/pull/314)) (967d60a)
- Potential fix for code scanning alert no. 149: Overly permissive file permissions ([#312](https://github.com/voltcyclone/PCILeechFWGenerator/pull/312)) (97c55ef)
- Potential fix for code scanning alert no. 150: Overly permissive file permissions ([#311](https://github.com/voltcyclone/PCILeechFWGenerator/pull/311)) (4f8d974)
- Potential fix for code scanning alert no. 252: Unhashable object hashed ([#310](https://github.com/voltcyclone/PCILeechFWGenerator/pull/310)) (7587753)
- Potential fix for code scanning alert no. 248: Wrong number of arguments in a class instantiation ([#309](https://github.com/voltcyclone/PCILeechFWGenerator/pull/309)) (e10a13a)
- Update project url ([#308](https://github.com/voltcyclone/PCILeechFWGenerator/pull/308)) (45395ea)

## [0.13.5] - 2025-08-22

### Other

- Bump vers ([#307](https://github.com/voltcyclone/PCILeechFWGenerator/pull/307)) (dba44c4)
- Consolidate contexts ([#281](https://github.com/voltcyclone/PCILeechFWGenerator/pull/281)) (47240c0)

## [0.13.4b9] - 2025-08-16

### Other

- Update README.md (683c4ee)
- Update README.md (6d22184)
- Update README.md (f78c1e5)
- Update README.md (ab26755)

## [0.13.3] - 2025-08-16

### Other

- JSON defined board in context ([#276](https://github.com/voltcyclone/PCILeechFWGenerator/pull/276)) (035553d)

## [0.13.2] - 2025-08-16

### Bug Fixes

- Fix loop ([#273](https://github.com/voltcyclone/PCILeechFWGenerator/pull/273)) (729b91d)

### Other

- Bump vers (d84fcf2)

## [0.13.1-patch.1] - 2025-08-16

### Other

- Template fixes ([#271](https://github.com/voltcyclone/PCILeechFWGenerator/pull/271)) (e2eb055)

## [0.13.1] - 2025-08-16

### Other

- Refactored caching and context handling (6f42305)

## [0.13.0] - 2025-08-15

### Other

- 12 1 local run fix ([#262](https://github.com/voltcyclone/PCILeechFWGenerator/pull/262)) (8ffbfd9)

## [0.12.2] - 2025-08-14

### Other

- More advanced fallbacks ([#259](https://github.com/voltcyclone/PCILeechFWGenerator/pull/259)) (650116a)

## [0.12.1] - 2025-08-14

### Bug Fixes

- Fix validation ([#252](https://github.com/voltcyclone/PCILeechFWGenerator/pull/252)) (b1c6659)

## [0.12.0] - 2025-08-14

### Other

- Tui fix ([#251](https://github.com/voltcyclone/PCILeechFWGenerator/pull/251)) (09ced74)

## [0.11.0] - 2025-08-13

### Bug Fixes

- Fix 75t board type ([#246](https://github.com/voltcyclone/PCILeechFWGenerator/pull/246)) (e1807aa)

### Other

- Board type bugfix ([#247](https://github.com/voltcyclone/PCILeechFWGenerator/pull/247)) (e10be77)

## [0.10.6] - 2025-08-12

### Other

- 10-5 fixes ([#241](https://github.com/voltcyclone/PCILeechFWGenerator/pull/241)) (cec3454)

## [0.10.5] - 2025-08-12

### Other

- Missing template context ([#239](https://github.com/voltcyclone/PCILeechFWGenerator/pull/239)) (d800669)

## [0.10.4] - 2025-08-12

### Other

- Post refactor fix ([#236](https://github.com/voltcyclone/PCILeechFWGenerator/pull/236)) (4f76884)

## [0.10.3] - 2025-08-11

### Other

- Doc updates ([#234](https://github.com/voltcyclone/PCILeechFWGenerator/pull/234)) (aed8ce6)

## [0.10.2] - 2025-08-11

### Bug Fixes

- Fix safety check ([#232](https://github.com/voltcyclone/PCILeechFWGenerator/pull/232)) (4d9b2fe)

## [0.10.1] - 2025-08-11

### Bug Fixes

- Fixes ([#230](https://github.com/voltcyclone/PCILeechFWGenerator/pull/230)) (ac8190f)

### Other

- Site to cloudflare worker ([#229](https://github.com/voltcyclone/PCILeechFWGenerator/pull/229)) (0afddd7)
- Delete CNAME (6c5e438)
- Create CNAME (0bb90ea)

## [0.9.13] - 2025-08-10

### Bug Fixes

- Timing missing function ([#226](https://github.com/voltcyclone/PCILeechFWGenerator/pull/226)) (6e2907d)

### Other

- Bump version ([#227](https://github.com/voltcyclone/PCILeechFWGenerator/pull/227)) (76ecf1d)

## [0.9.12] - 2025-08-10

### Other

- Last remplating fix ([#224](https://github.com/voltcyclone/PCILeechFWGenerator/pull/224)) (54a82f7)
- Fix int tests ([#222](https://github.com/voltcyclone/PCILeechFWGenerator/pull/222)) (7c589e3)

## [0.9.11] - 2025-08-09

### Bug Fixes

- More defensive templating ([#221](https://github.com/voltcyclone/PCILeechFWGenerator/pull/221)) (29da3f6)

## [0.9.10] - 2025-08-09

### Bug Fixes

- Fix ([#219](https://github.com/voltcyclone/PCILeechFWGenerator/pull/219)) (4adab34)

### Other

- Update CI and check templates ([#216](https://github.com/voltcyclone/PCILeechFWGenerator/pull/216)) (c15a01b)

## [0.9.9] - 2025-08-07

### Other

- Fixed template args (8fabdf2)
- Bump actions/download-artifact ([#210](https://github.com/voltcyclone/PCILeechFWGenerator/pull/210)) *(deps)* (536aaee)

## [0.9.8] - 2025-08-07

### Other

- Check version ([#212](https://github.com/voltcyclone/PCILeechFWGenerator/pull/212)) (d191b7d)
- Reformat (47bc1f4)

## [0.9.7] - 2025-08-06

### Other

- Fix counter_width var mismatch ([#208](https://github.com/voltcyclone/PCILeechFWGenerator/pull/208)) (92d9037)

## [0.9.6] - 2025-08-05

### Other

- Error rate tracking fix ([#206](https://github.com/voltcyclone/PCILeechFWGenerator/pull/206)) (d56d286)

## [0.9.5] - 2025-08-05

### Bug Fixes

- Fixed "Diagnostic engine failed: Check.__init__() got an unexpected keyword argument 'prefix'" error ([#200](https://github.com/voltcyclone/PCILeechFWGenerator/pull/200)) (418cfbe)

## [0.9.4] - 2025-08-04

### Other

- Fix perf analysis ([#197](https://github.com/voltcyclone/PCILeechFWGenerator/pull/197)) (d8c4b93)
- Fix project saving ([#196](https://github.com/voltcyclone/PCILeechFWGenerator/pull/196)) (3b37e0b)

## [0.9.3] - 2025-08-02

### Other

- Implement extended cap msix and remove fallbacks ([#193](https://github.com/voltcyclone/PCILeechFWGenerator/pull/193)) (bd04d1d)

## [0.9.2] - 2025-08-02

### Other

- Swap this back ([#190](https://github.com/voltcyclone/PCILeechFWGenerator/pull/190)) (dc797ec)

## [0.9.1] - 2025-08-02

### Other

- Wake up devices ([#189](https://github.com/voltcyclone/PCILeechFWGenerator/pull/189)) (0fdd89d)
- Update README.md (f837ae4)

## [0.9.0] - 2025-08-01

### Other

- Advanced behavior handling ([#186](https://github.com/voltcyclone/PCILeechFWGenerator/pull/186)) (7eec3ee)

## [0.8.0] - 2025-07-30

### Other

- Fix imports and acs ([#183](https://github.com/voltcyclone/PCILeechFWGenerator/pull/183)) (6ebfe97)
- Fixes for config file discovery and fallbacks ([#181](https://github.com/voltcyclone/PCILeechFWGenerator/pull/181)) (a082c13)
- Bump nokogiri from 1.18.8 to 1.18.9 ([#154](https://github.com/voltcyclone/PCILeechFWGenerator/pull/154)) (1928f20)

## [0.7.9] - 2025-07-26

### Other

- Some formatting errors ([#177](https://github.com/voltcyclone/PCILeechFWGenerator/pull/177)) (a3bc133)

## [0.7.8] - 2025-07-25

### Bug Fixes

- Fix error handling ([#175](https://github.com/voltcyclone/PCILeechFWGenerator/pull/175)) (77fc95c)

## [0.7.7] - 2025-07-24

### Other

- None type ([#171](https://github.com/voltcyclone/PCILeechFWGenerator/pull/171)) (533a07f)
- Template generation bugfix ([#169](https://github.com/voltcyclone/PCILeechFWGenerator/pull/169)) (1a64aa5)

## [0.7.6] - 2025-07-23

### Other

- Ip core bugfix ([#166](https://github.com/voltcyclone/PCILeechFWGenerator/pull/166)) (77c7575)

## [0.7.5] - 2025-07-23

### Other

- Fixing mmio logic ([#164](https://github.com/voltcyclone/PCILeechFWGenerator/pull/164)) (b3433f2)
- Improve doc page ([#163](https://github.com/voltcyclone/PCILeechFWGenerator/pull/163)) (a4c0f97)
- Bump actions/setup-python in /.github/workflows ([#155](https://github.com/voltcyclone/PCILeechFWGenerator/pull/155)) *(deps)* (c7d0d48)

## [0.7.4] - 2025-07-23

### Other

- Fix iommu bug ([#157](https://github.com/voltcyclone/PCILeechFWGenerator/pull/157)) (081bc50)

## [0.7.3] - 2025-07-22

### Other

- 151 072 error ([#153](https://github.com/voltcyclone/PCILeechFWGenerator/pull/153)) (8408c55)
- Enforce packages (f913901)

## [0.7.2] - 2025-07-21

### Other

- Safe logging ([#150](https://github.com/voltcyclone/PCILeechFWGenerator/pull/150)) (1b4a52d)

## [0.7.1] - 2025-07-21

### Other

- Bugfix with some deprecated device profile handling ([#147](https://github.com/voltcyclone/PCILeechFWGenerator/pull/147)) (298a6e3)

## [0.7.0] - 2025-07-21

### Bug Fixes

- Fix site 1 more time ([#142](https://github.com/voltcyclone/PCILeechFWGenerator/pull/142)) (c2e8ffd)

### Other

- More donor info and advanced device templates ([#144](https://github.com/voltcyclone/PCILeechFWGenerator/pull/144)) (bcb95fb)
- Update pysa.yml (9d3bfb8)
- Create pysa.yml (79d35a3)
- Potential fix for code scanning alert no. 27: Workflow does not contain permissions ([#140](https://github.com/voltcyclone/PCILeechFWGenerator/pull/140)) (a651a88)
- Potential fix for code scanning alert no. 28: Workflow does not contain permissions ([#139](https://github.com/voltcyclone/PCILeechFWGenerator/pull/139)) (07e1512)

## [0.6.5] - 2025-07-19

### Other

- Fix missing constants ([#138](https://github.com/voltcyclone/PCILeechFWGenerator/pull/138)) (1719fc1)
- Potential fix for code scanning alert no. 31: Workflow does not contain permissions ([#135](https://github.com/voltcyclone/PCILeechFWGenerator/pull/135)) (7c0ca1b)

## [0.6.4] - 2025-07-19

### Other

- Constants bugfix ([#134](https://github.com/voltcyclone/PCILeechFWGenerator/pull/134)) (3afbcc9)
- Unit tests and fmt ([#133](https://github.com/voltcyclone/PCILeechFWGenerator/pull/133)) (634481d)
- Potential fix for code scanning alert no. 32: Workflow does not contain permissions ([#132](https://github.com/voltcyclone/PCILeechFWGenerator/pull/132)) (91c373e)
- Update _config.yaml (958761c)
- Update jekyll-gh-pages.yml (53c193a)

## [0.6.3] - 2025-07-19

### Other

- Revamp pages and clean out old templates ([#129](https://github.com/voltcyclone/PCILeechFWGenerator/pull/129)) (760b5df)

## [0.6.2] - 2025-07-18

### Bug Fixes

- Fix error ([#125](https://github.com/voltcyclone/PCILeechFWGenerator/pull/125)) (c0d0ad4)

## [0.6.1-beta.1] - 2025-07-18

### Bug Fixes

- Fix bug ([#114](https://github.com/voltcyclone/PCILeechFWGenerator/pull/114)) (cfcf8d2)

### Other

- Bump unit coverage, add more dynamic capability patching ([#122](https://github.com/voltcyclone/PCILeechFWGenerator/pull/122)) (4156543)

## [0.6.0-beta.1] - 2025-07-17

### Other

- Fmt and fix some paths ([#111](https://github.com/voltcyclone/PCILeechFWGenerator/pull/111)) (2076858)
- More features ([#110](https://github.com/voltcyclone/PCILeechFWGenerator/pull/110)) (25e799f)
- More features ([#109](https://github.com/voltcyclone/PCILeechFWGenerator/pull/109)) (5dcb361)
- Create summary.yml (fd18e9a)

## [0.5.9] - 2025-07-14

### Other

- Bugfix podman python path ([#105](https://github.com/voltcyclone/PCILeechFWGenerator/pull/105)) (97b6633)
- Clean up docs ([#102](https://github.com/voltcyclone/PCILeechFWGenerator/pull/102)) (e22665d)

## [0.5.8] - 2025-07-14

### Other

- Multiple driver bugfix ([#101](https://github.com/voltcyclone/PCILeechFWGenerator/pull/101)) (0c841f0)
- Bump actions/setup-python from 4 to 5 ([#96](https://github.com/voltcyclone/PCILeechFWGenerator/pull/96)) *(deps)* (330b2b1)

## [0.5.7] - 2025-07-09

### Other

- Refactor nesti ([#95](https://github.com/voltcyclone/PCILeechFWGenerator/pull/95)) (2fcb550)
- Update README.md (9907023)
- Fix empty readme (9b29919)

## [0.5.6] - 2025-07-02

### Other

- Fix ([#89](https://github.com/voltcyclone/PCILeechFWGenerator/pull/89)) (7162ab2)
- Bump actions/setup-python from 4 to 5 ([#7](https://github.com/voltcyclone/PCILeechFWGenerator/pull/7)) *(deps)* (6b77e5d)
- Update after wiki change (c013980)

## [0.5.5] - 2025-06-24

### Bug Fixes

- 修复VFIO设备绑定和容器链接顺序问题 ([#80](https://github.com/voltcyclone/PCILeechFWGenerator/pull/80)) *(vfio)* (69d1cdf)

### Other

- Correction of common errors during the initial launch ([#64](https://github.com/voltcyclone/PCILeechFWGenerator/pull/64)) (72e52f6)

## [0.5.4-beta.2] - 2025-06-20

### Other

- Additional logging, some vfio fixes when 2 processes have it open ([#76](https://github.com/voltcyclone/PCILeechFWGenerator/pull/76)) (fb4ca0d)
- Add modprobe to container (76863b1)
- Add force script (552843d)
- Clean up docs (789e1ab)

## [0.5.4-beta.1] - 2025-06-20

### Other

- Many vfio fixes and logging ([#73](https://github.com/voltcyclone/PCILeechFWGenerator/pull/73)) (88fffb8)
- Msix additional read ([#71](https://github.com/voltcyclone/PCILeechFWGenerator/pull/71)) (1dfc85c)

## [0.5.3-beta.4] - 2025-06-19

### Other

- Improve uniqueness protection ([#69](https://github.com/voltcyclone/PCILeechFWGenerator/pull/69)) (ced73ee)

## [0.5.3-beta.3] - 2025-06-18

### Other

- Remove fallbacks and legacy cli code ([#66](https://github.com/voltcyclone/PCILeechFWGenerator/pull/66)) (d51a1a3)

## [0.5.3-beta.2] - 2025-06-18

### Other

- Improve VFIO error handling and add fix script ([#65](https://github.com/voltcyclone/PCILeechFWGenerator/pull/65)) (67ed2da)

## [0.5.3-beta] - 2025-06-17

### Other

- Another refactor ([#58](https://github.com/voltcyclone/PCILeechFWGenerator/pull/58)) (29404d0)
- Create CODE_OF_CONDUCT.md (6fe1bdf)
- Update README.md (75f810d)
- Update README.md (bc99c81)
- Update bug_report.md (6755055)
- Update bug_report.md (b8fbd7e)
- Update issue templates (c92ca69)

## [0.5.2] - 2025-06-15

### Other

- Add final tcl steps ([#49](https://github.com/voltcyclone/PCILeechFWGenerator/pull/49)) (dbbb780)

## [0.5.1] - 2025-06-15

### Other

- Auto-generate constraints ([#48](https://github.com/voltcyclone/PCILeechFWGenerator/pull/48)) (3f4e9c1)

## [0.5.0] - 2025-06-15

### Other

- Update README.md ([#46](https://github.com/voltcyclone/PCILeechFWGenerator/pull/46)) (6296945)
- Refactor into templates ([#43](https://github.com/voltcyclone/PCILeechFWGenerator/pull/43)) (6363989)
- Bump softprops/action-gh-release from 1 to 2 ([#8](https://github.com/voltcyclone/PCILeechFWGenerator/pull/8)) *(deps)* (0a667b1)
- Fix CI ([#39](https://github.com/voltcyclone/PCILeechFWGenerator/pull/39)) (7c2774d)

## [0.4.0] - 2025-06-14

### Other

- Lots of cleanup ([#38](https://github.com/voltcyclone/PCILeechFWGenerator/pull/38)) (1e08bdb)

## [0.3.1] - 2025-06-13

### Other

- Clean up tests and modular build (d120733)

## [0.3.0] - 2025-06-11

### Other

- Codebase refactor, msix improvements, better compatibility messaging ([#35](https://github.com/voltcyclone/PCILeechFWGenerator/pull/35)) (c5f734c)

## [0.2.2] - 2025-06-11

### Other

- Mismatched vars, improved empty set guards (a01fa3d)

## [0.2.1] - 2025-06-10

### Other

- Fix tcl formatting ([#32](https://github.com/voltcyclone/PCILeechFWGenerator/pull/32)) (fbae861)
- Create SECURITY.md (12635f8)

## [0.2.0] - 2025-06-10

### Other

- Fixed Vivado version finder ([#30](https://github.com/voltcyclone/PCILeechFWGenerator/pull/30)) (1388f9b)
- Improve emulation depth ([#29](https://github.com/voltcyclone/PCILeechFWGenerator/pull/29)) (b2ea7be)

## [0.1.10] - 2025-06-09

### Other

- Bumped version (8890fce)
- Fmt (4ebcc44)
- Fix textual version (0d12ed6)
- Clarified some runtime env info ([#27](https://github.com/voltcyclone/PCILeechFWGenerator/pull/27)) (457f89d)

## [0.1.9] - 2025-06-08

### Other

- Bugfix in state machine code and tui options ([#26](https://github.com/voltcyclone/PCILeechFWGenerator/pull/26)) (de7ecdb)

## [0.1.8] - 2025-06-08

### Other

- Bugfix- driver is already bound ([#25](https://github.com/voltcyclone/PCILeechFWGenerator/pull/25)) (331a0ac)
- Add windows ps1 script (904972e)
- Add sudo wrapper info (d62d13d)

## [0.1.7] - 2025-06-06

### Other

- More linux bugfixes ([#22](https://github.com/voltcyclone/PCILeechFWGenerator/pull/22)) (71e177b)

## [0.1.6] - 2025-06-06

### Other

- Readd gitignore ([#21](https://github.com/voltcyclone/PCILeechFWGenerator/pull/21)) (81abe81)
- Remove these ([#20](https://github.com/voltcyclone/PCILeechFWGenerator/pull/20)) (d6136a9)
- Improve kernel module stability and compatibility ([#19](https://github.com/voltcyclone/PCILeechFWGenerator/pull/19)) (9a304d8)
- Name package properly ([#18](https://github.com/voltcyclone/PCILeechFWGenerator/pull/18)) (d927a82)

## [0.1.5] - 2025-06-06

### Other

- Update pyproject.toml (46f0b1a)
- Commit this ([#17](https://github.com/voltcyclone/PCILeechFWGenerator/pull/17)) (7406468)
- Check for kernel module ([#16](https://github.com/voltcyclone/PCILeechFWGenerator/pull/16)) (62f48f7)
- Update README.md (10b8a45)

## [0.1.4] - 2025-06-05

### Other

- Bugfix containerfile ([#15](https://github.com/voltcyclone/PCILeechFWGenerator/pull/15)) (c2e5f10)

## [0.1.3] - 2025-06-05

### Other

- Add pypi build stuff ([#13](https://github.com/voltcyclone/PCILeechFWGenerator/pull/13)) (b49f85f)
- Bump actions/checkout from 3 to 4 ([#10](https://github.com/voltcyclone/PCILeechFWGenerator/pull/10)) *(deps)* (39c13da)

## [0.1.2] - 2025-06-04

### Bug Fixes

- Fix container pins ([#5](https://github.com/voltcyclone/PCILeechFWGenerator/pull/5)) (1b18762)

### Other

- Ci bugfixes ([#12](https://github.com/voltcyclone/PCILeechFWGenerator/pull/12)) (3478c44)
- Bump docker/build-push-action from 5 to 6 ([#11](https://github.com/voltcyclone/PCILeechFWGenerator/pull/11)) *(deps)* (dbb4dcf)
- Update .dockerignore ([#6](https://github.com/voltcyclone/PCILeechFWGenerator/pull/6)) (c804ffc)

## [0.1.1] - 2025-06-04

### Other

- Generate image automatically (7179ae4)
- Add generator test (9120487)
- Clean tests, fix doc formatting, finish profiling implementation (f5b6150)

## [0.1.0] - 2025-06-03

### Bug Fixes

- Fix ubuntu image (76da3cf)

### Other

- Update .dockerignore (0a914f7)
- Update README.md (b75cf31)
- Fix container (b7ea5b4)
- Async fix (0870b4d)
- Isort (27ebdb0)
- More test fixes (90222ab)
- Pull dynamic tests (a295901)
- Create jekyll-gh-pages.yml (0304172)

### Refactoring

- Refactor tests (723e61f)

## [0.0.1-beta] - 2025-06-02

### Bug Fixes

- Fixing tests (def1d81)

### Other

-  (7d00d1c)
- Isort (ca500b9)
- Less coverage (2bae5fd)
- Couple fixes (988675e)
- Lil more cleaning (ee638ea)
- Add TUI (de26063)
- Create dependabot.yml (a0dd714)
- Typo (dedc19f)
- Type fixes (2bd3259)
- Add phase 3 deeper modeling (f9e573c)
- Add ci and phase 1 enhancements (21b248b)
- Initial commit (df4eafb)
- Initial commit (b616e67)


