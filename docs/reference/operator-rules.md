---
title: Operator rules
parent: Reference
nav_order: 99
---

# Operator rules

Every rule of the operator rule register, `operator-rules.json` in the agentihooks bundle, in register order: its id, the date
the operator gave it when the register knows it, the bundle file it was taken from and every place it must appear. The
rule's words stay in the bundle, which is private; read them there by id. A path naming the home lab shows `<lab>` in
its place. The bundle's own tests check each rule in each of its places. `python -m scripts.instruction_register.operator_rules render` writes this page from the register;
`check` fails when the page no longer matches it, and `tests/test_docs_operator_rules.py` fails when the page is edited
by hand.

Rules the register took from swarm culture or seat canon are checked against a live swarm with `agentihooks swarm
<slug> culture check`, which names each such rule that the culture and the canon notes of the master seats no longer hold.

## Rules

### operator-ubuntu-travel-laptop-access

Date: 2026-12-07. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `docs/ssh-ubuntu.md`, `docs/ssh-ubuntu.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f989f9f63c0d1a04

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-7b9a5aa3bd377341

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-eb9f40af75c1cadf

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-93dbd82cbe2f50b8

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-b8d38d476b23e6b5

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-56d63283ca9330fb

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-0cc8d17a00079bd6

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-095d0bbb695461e3

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-08ccdd6f611f9c74

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-0f9b22d9018091bf

Date: unknown. Source: `.claude/rules/code-intelligence.md`. Places: `.claude/rules/code-intelligence.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-e5e8a0babac66aba

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-ccbdf38ee5c156c3

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-db9aad0e6770002e

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-5b4a7413a73c38c9

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-b5ebe44db7015f35

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-e47a496f3b3d709a

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-864b0f19de53e130

Date: unknown. Source: `.claude/rules/completion-ownership.md`. Places: `.claude/rules/completion-ownership.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-b2019a697ca0f4b1

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b98570646efdd4a5

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fa1e5c1cbe0a7234

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6a8787b47d78bdfc

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8330ad2dcbc9719d

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-09016dfd59b6a3dd

Date: unknown. Source: `.claude/rules/credential-files.md`. Places: `.claude/rules/credential-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6214885d319635f8

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-855555a9fa61d457

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-530008dfb516dba7

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-aa5bfbc49ea27dfe

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ea5b0e2c49a84e7a

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5e065d5043a4d2a8

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7e7569797f1c5a73

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e0527e280deb633e

Date: unknown. Source: `.claude/rules/disk-hygiene.md`. Places: `.claude/rules/disk-hygiene.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-55c877bc35bab602

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4c539890457cd6e7

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2224544ae5d673e9

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1681106771ec61a7

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5b52fd602177d9c5

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3e65d932f693bf64

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d85a648280f3b6df

Date: unknown. Source: `.claude/rules/doctor.md`. Places: `.claude/rules/doctor.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c76ed1d6f1b12d11

Date: unknown. Source: `.claude/rules/durability.md`. Places: `.claude/rules/durability.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c2e01ce9903ccea2

Date: unknown. Source: `.claude/rules/durability.md`. Places: `.claude/rules/durability.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-68808c4c9614c006

Date: unknown. Source: `.claude/rules/durability.md`. Places: `.claude/rules/durability.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2aeac0a442c5ed54

Date: unknown. Source: `.claude/rules/durability.md`. Places: `.claude/rules/durability.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4c0d22b8a80279af

Date: unknown. Source: `.claude/rules/durability.md`. Places: `.claude/rules/durability.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-122118d1e4546803

Date: unknown. Source: `.claude/rules/git-workflow.md`. Places: `.claude/rules/git-workflow.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1cd97ce4c77769fe

Date: unknown. Source: `.claude/rules/git-workflow.md`. Places: `.claude/rules/git-workflow.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-da54444756400477

Date: unknown. Source: `.claude/rules/git-workflow.md`. Places: `.claude/rules/git-workflow.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-961ec2efe9cb49b0

Date: unknown. Source: `.claude/rules/git-workflow.md`. Places: `.claude/rules/git-workflow.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a620a4ad058cd547

Date: unknown. Source: `.claude/rules/git-workflow.md`. Places: `.claude/rules/git-workflow.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fbab86f442276bfb

Date: unknown. Source: `.claude/rules/handoffs.md`. Places: `.claude/rules/handoffs.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2f20e751f79f0831

Date: unknown. Source: `.claude/rules/handoffs.md`. Places: `.claude/rules/handoffs.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-eff91e34964ee1af

Date: unknown. Source: `.claude/rules/handoffs.md`. Places: `.claude/rules/handoffs.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-15ff0d88e597863a

Date: unknown. Source: `.claude/rules/handoffs.md`. Places: `.claude/rules/handoffs.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ec9c061a2fd76287

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-85046614290ce9bd

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-540257365f778a58

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-81e09d6f1904cb03

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-923e788d7d86126e

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3936c7e3d919c9cd

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-27133ca20055d766

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-cf3dcd952dd866d4

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-64b6139e76e64fdd

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ded5aebc213cc417

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a6ef52b3b5202fd7

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1a719fa6b0b4c3d0

Date: unknown. Source: `.claude/rules/operator-behavior.md`. Places: `.claude/rules/operator-behavior.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7faa53a1bd7216f0

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-116bde82c569d6a9

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a2d555ccd91e70cb

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c99d37be35d5333f

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a428d90b47f6c19d

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5ebf509c58623dff

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c4a0c99d3862c125

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2c3ab67e5b2fa8fd

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a66b11528587d52c

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bc8775493f40eec2

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e21728413a841235

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c800ddd9f86e715f

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3179eccbf9fc4701

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-da9677c3933975e1

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fe986752a8d48748

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f1d05588d8267728

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5aa1be11d5280974

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ad9f90c8b4fa3034

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b10b57402c81429f

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-417c6a49037f25ac

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2044e0dbb7a7bad7

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4d4e0e92f0a71844

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-24b4b13d3ce5601b

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0afbfd946157cf45

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-70757645a7575cae

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2d25f5e25c65fefc

Date: unknown. Source: `.claude/rules/operator-code-review.md`. Places: `.claude/rules/operator-code-review.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-59e6c86be34a7943

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `profiles/master/CLAUDE.md`, `.claude/settings.overrides.json`, `.claude/settings.overrides.json`, `.claude/settings.overrides.json`, `feature-map.json`.

### operator-83788f7e436b85a1

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3888199039703623

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6e28e626a53640ef

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fc5ed8c71ea3e8a6

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-4e3dbd91ae996b23

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-99cb5bb9da306145

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-fc105ef5d0b3a494

Date: 2026-12-03. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-185c8737c4ca36af

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-e4cccc15fd31f0d4

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-1d3ad8040849bb85

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-ecdd2e9cf4bc7334

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-13fb6a7d624ec966

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-2174375896f168d2

Date: 2026-10-22. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-0f977ecbff205251

Date: 2026-10-21. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-c375f1f32f30bc73

Date: 2026-10-19. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-87e687985ed5191a

Date: 2026-10-25. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-2cf2439cbc8eb001

Date: 2026-10-25. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-43fcae554e6c1cb7

Date: 2026-10-26. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-6963a8f0988fd420

Date: 2026-10-26. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-04b0f0c29aab7085

Date: 2026-10-28. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-25fd89b1c0726cb5

Date: 2026-10-29. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-239307a257b16b7b

Date: 2026-10-31. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-f91da1fd660995d7

Date: 2026-11-01. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-32e39471dfdb757d

Date: 2026-11-04. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-507965267e43b82e

Date: 2026-11-06. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-f6b9b3ef2af4a38a

Date: 2026-11-06. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-e586831f4b94c0c3

Date: 2026-11-15. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-a8bfca334842d9fe

Date: 2026-11-21. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-4c010b846b3f2be6

Date: 2026-11-21. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-059743bef468a1c6

Date: 2026-11-26. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-207ac490ec0573b0

Date: 2026-11-26. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-8abf439dfd52dd27

Date: unknown. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-d6b854167883d249

Date: 2026-12-03. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-5cebed5ad9d57a12

Date: 2026-12-05. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `.claude/rules/operator-rules.md`.

### operator-fb6b546c33df54dc

Date: unknown. Source: `.claude/rules/python-files.md`. Places: `.claude/rules/python-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d1821a2f0c846b8f

Date: unknown. Source: `.claude/rules/python-files.md`. Places: `.claude/rules/python-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9786ee976861f7e7

Date: unknown. Source: `.claude/rules/python-files.md`. Places: `.claude/rules/python-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-11a7cca575ef39f2

Date: unknown. Source: `.claude/rules/python-files.md`. Places: `.claude/rules/python-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-54c3c9165a10ecb5

Date: unknown. Source: `.claude/rules/python-files.md`. Places: `.claude/rules/python-files.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c3b6a70977de95c6

Date: unknown. Source: `.claude/rules/shell-scripts.md`. Places: `.claude/rules/shell-scripts.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-caf0f00276bceb54

Date: unknown. Source: `.claude/rules/shell-scripts.md`. Places: `.claude/rules/shell-scripts.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5a4750c424f6b7d3

Date: unknown. Source: `.claude/rules/shell-scripts.md`. Places: `.claude/rules/shell-scripts.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-de0ca0ccd51b60f2

Date: unknown. Source: `.claude/rules/shell-scripts.md`. Places: `.claude/rules/shell-scripts.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7c2e08738891671a

Date: unknown. Source: `.claude/rules/shell-scripts.md`. Places: `.claude/rules/shell-scripts.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d5b2f5173426da8d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3d61be54485c5f5f

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-309f9f3690011c00

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1e17f616cb43976d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-186d07cabf6e1aaa

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-87f1c47617d8297b

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e018929ad6b29f40

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c108207e3e63d719

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1e5e886435df0e54

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-673e015acbcf77c1

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5379cd44b7171a93

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-90043aa98e492dfc

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f500b21f7d0abff0

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ecd711672a3f763e

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5d6828355790318f

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-af507ebf1470e068

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0c0aa4c1974852fd

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3e2c86aabd63f1cd

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-88b371b8be42f39a

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-250c45cc4d8df9d8

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f85e85ad406ab1d2

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2c9ee15328fe011b

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-062302dbf9cff0be

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2416af649368390a

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-77cfc127aade371b

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-53d8e08ef83660c6

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-992421a872599f66

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6efe9fa76b8cc4c2

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f1c7c919ceb9b31d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4ffe7615e3e0f1aa

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a6e454697975d63d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dada8c54e95ff66a

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-03f29e78c9dc2ac0

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-17b283c38c3a1348

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-aaef21dffeabff4f

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-27c1f726abbb2fd4

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a2f35ca09b2147a0

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ec8dcc674ce1057b

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-747c1e9ec6784853

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a865f61b103e229e

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2d951177a354e5ed

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-56a696d411c4a8c2

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0f290e8c67011fff

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-cf3c08577c0e5fbd

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-446b578521260a8f

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5d0d5ec8ba6de82b

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b53c68ab52b8589d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-106aeb3623a18dbb

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dbcae3aa41f265eb

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d757576561129684

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a16154518d4dfe93

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0155d934cad5a29d

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d2d3e3d6d4a9d7e9

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ffb6184924043405

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7add5ab4c5933850

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-017b9e1b67792fd7

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6e3b0417d1cd5847

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-655f800430fb486c

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3d35ed1881fed0a4

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d0f757de5b173159

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a9728bbed6ee3682

Date: unknown. Source: `.claude/skills/spreadsheet-manifest/SKILL.md`. Places: `.claude/skills/spreadsheet-manifest/SKILL.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f02d0ac5eb2087e1

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c3f7f0cf825a33e3

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b15e065dbc35baaf

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-42b4e85fbbb13706

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-37b834faece16f07

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1f0c72695a11e0cb

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a586482ef6a23a39

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a2da170452df483b

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-05b936eb2c67f7dc

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6a5cc3daf1c5ec85

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c15f558c35dc4793

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a408d0fe07165f97

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1f39690f593584dc

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-579ab4b4821d0f2a

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-def5db60c08f504d

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4e54337f1e25802e

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-aa8a33418720e302

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f8bea4b1c874c5db

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-20a3b7d2a35204e4

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1a3f75ade0e9e7c2

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9a845f09d4cc55b4

Date: unknown. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c89193977d7c70b9

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-420f452ce3e19167

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-67667cbc8ba6c2c7

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-5999ab6e7d4a9cb1

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-ac24a261c20c1c73

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-bc56350dae305026

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-eb6d13e2b4400f65

Date: unknown. Source: `.claude/rules/worktrees.md`. Places: `.claude/rules/worktrees.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-526b8d1ee20a8103

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-40135aa7411d3008

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3576ba6ead37f05f

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b15fd6d5fedffcea

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-80a9fa12bd3b7415

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c66bd1ab3f7f64d0

Date: 2026-10-30. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-92470ec76df8904e

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a047be83dfa11232

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c57896ad640957ee

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-10c7afc6d569ad54

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-08cb93dbf5f1899a

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b9b6aed5099ee632

Date: unknown. Source: `profiles/master/.claude/rules/troubleshooting-mode.md`. Places: `profiles/master/.claude/rules/troubleshooting-mode.md`, `profiles/master/CLAUDE.md`, `feature-map.json`, `enforcements.json`.

### operator-e4f3068e1ee1c70d

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-581617ed362648b8

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9883b8d3a35e0bf3

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9e9a2041ba956d11

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `.claude/settings.overrides.json`, `.claude/settings.overrides.json`, `.claude/settings.overrides.json`, `feature-map.json`.

### operator-f7122f0638a82023

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-139176b6ad85f6ea

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fc5a334216e99a63

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fdab315dfa53f2e3

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3c36a43936855311

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e31bc86ff47ff3cd

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-78ca14822e8a49e0

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-40c0f86111bbba28

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7d9c3f09166bf8ff

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e288d598a4f4492b

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d256acb9c672a878

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2458bc5fb8b194c1

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-18292835a6ee5b94

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-840b9fc5def25da3

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ffe7c3923f3b27b5

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a940e4a194ddfa45

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8eea03b5dea1b459

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dd278b85f4364e24

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-063b22cf36252855

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0fa0a04e4c514dd0

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5c6fd267d4b861d3

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e0dacf474a672bf7

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6bfa86948d5d3f57

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6edb355f6adf7f15

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-278931cc4c0e5b16

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d9519bfefdff8490

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d8ec04266161c75e

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2f6120e08f4d511b

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b3822a6d39073ff1

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-564c22e8a40cdee2

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0c4a50b5ab0ef352

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-96d955a26affe30b

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9d266aa5359752fd

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f54a25f1e79f3e25

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ddb07161d72a7228

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-37ef098f2d0365b5

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c3a42f339b3759ca

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e6190b878f7fcd30

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fe5468d2b2bfbb74

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ebb1fb3a09749d63

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-902ae3eb58000d56

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9280b551f0d4b195

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5393a5b3f4bbe794

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a82ab3dc15ad857b

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b32bd96a10daecdc

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b9f92c81b5833731

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e13b42cc5cb0a020

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c08d59e4d3a09e6f

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-08fb415c516694db

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-58e7c663ca660157

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5ef810469a03f140

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-259b20331e0e246c

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3cde8859de84306a

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c00a533ad9e4b657

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-599425f4efc34070

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-71baea6e72a2fe56

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-14695138ea7d9aec

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d6b69ebea262a2c2

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-62acefa331d8e398

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bc6bb463cd0ed529

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f617aa7c5220be8e

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-da17e087780ada4c

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-40533d78c95ce481

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5e47c790208ee829

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-eb90ee5047c3a2c2

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8d25603aa6e625b7

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a83a900762269e66

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a657ea94e8225207

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a97807fb07e9befb

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-521b2c48201baae3

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c9d4f7dfea295980

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c62be5ff57a3c4c7

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-709b207cb6bca431

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ff5bd894cee2db1c

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-11ac105d327a276e

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-76119718d8ec8b64

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4d0e977cda50bd5c

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3340d2b762ea1ae8

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6e44e5b5b9a48271

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-cd042dab3aef4258

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-74bc6d69ffafa1ae

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-50b1b85eb1668ae6

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b36e47d90baa5db8

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-09c13caed78ea4de

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1c70572325979337

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1819aa6aac94c37a

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3c2de22dfdc3dcef

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-690d98c46455bc53

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2c2c5006ec03c2cc

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-00d316f530215ba8

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-148bc9bdad6c37ad

Date: unknown. Source: `manifestos/<lab>-CORE-CI-MANIFESTO.md`. Places: `manifestos/<lab>-CORE-CI-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-20ad6becdb106460

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bf4ced5367565d9e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9a20cb9542570672

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f00446b5103e7606

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-76aeab26c9e7305e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2ba663b81fb07b14

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c7052c8720016953

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-57b3d03f1a6b230d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b6e8940852bcb155

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-df3aac22790bee34

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8d5e8b0b6fc03ebe

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-764a223e2e489670

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-47a250e1d58da70a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-207be954b63d76ed

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1e9b5d081ff24505

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-09bb7442a9b66e8f

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f58bbf4ea9973c28

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-60bccc9bc47a2bab

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-11d423aac3a1cf4a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fc1d382c7af4857d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-612d36557a1507ce

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-95897390d1ca231b

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-24af64f31299e3a7

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ea483ebd60e53381

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d0ea678bd9251c78

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ac3cf532de34fb19

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d54d4eb511db700e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-121d0243607d9ee0

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c6fe779805d63288

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-225ecaa6b2509a5d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fd8be8ca38b6e72d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-abdeca62b77d0f13

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1427f79d0a7c1778

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9de0fcb09097c0ae

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3d5643da8eb4de2d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-43c811c1dc44c816

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7867a92987ca682d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-17e542e71431f33f

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4a47d7fb4f546a3f

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-54761f06a70b9075

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ff0d7b6e60516baa

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8bda498ae3b0fce0

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d86b522fea96f32b

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c08e6f69d962f0a5

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-79ad288594fab0b4

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6ffe2febe02a6a46

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9645455daf649b33

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ef6cc75128fb7e93

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-844eb7a0388a7bff

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-75914e79d3a7003a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6056c14372a5db4a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-acab8a11a5925b35

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-051dba66bb6168b1

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-809a65b60b277d5e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-697e163e416ff456

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-461e013662a32a50

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-14f17418ad38d5e8

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4c79beefa66a7b5e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0a1d1a213550c042

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-034d38626aadc6f1

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-609720168cec8e05

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c564071cabe0d27f

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3bc133c6e815d9fa

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-442191a61b203525

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9adc2e3db4aef97e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-66aef664151ab854

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3735cc5ced6fb65e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-85854cd3fda29939

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ec2676cac4b565e5

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-101f117c58b6cb90

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2cb6e66191c49c9e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8f37edb3ba0e8228

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b2bc613703e86ba2

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ab86c3abd1f0e190

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f1691b4dee644d5a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9d6ec373e3fd187a

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4190ab2e00e7d23f

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8365fcfd5f06268b

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-753f12d092e000a9

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7fad57e43cda5efc

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3a5016d61f5dc518

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8f6b489d7de65a3c

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fd5a864fa5b598df

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a59fb5cd45fdd109

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-05ab269f00348aeb

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6e5fdd8e5ec5878e

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-60a9ed355831eaa6

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e290b2434555a8ce

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c9a7b38aec62cfdd

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ac2ce54027965da6

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-abaac17f611ee881

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-df74f4d02d9b6a37

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e2b7255c5e6bb18d

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4cccfe50d89898e8

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1e38b90934fd6afa

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4c6c77096a4dea24

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f2176076985957dd

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8475ab47a9e3b277

Date: unknown. Source: `manifestos/CI-GUARDRAILS-MANIFESTO.md`. Places: `manifestos/CI-GUARDRAILS-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1973d47cb9ec79f0

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-13ed39299ae7ca4d

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7265d44b990d42c5

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-177a840ce9e0f2b6

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ba9b0eccaaf15245

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e5b96a8ef20cd037

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5c09c9c96535b882

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-afd599530bdd6d6a

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3d9d7de1cea4f3bb

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c8fd7bd21fd894a1

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c1fd5e3fd8fcf12e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2995c4ac1498f951

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4127a5f9c89466b6

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-80fb0543dd78b0be

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-aac9ac92a6f799a8

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-439ab22a99fc661a

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-61315498f578d0a2

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e32c6e9edd25959e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2b5341e8e767d12b

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8d645148c96abee1

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-092e81fd14982254

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b5a208aa7f3f9acb

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1ff0a380ef820e0d

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-551265c2361d901c

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-36d1955e515d726e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-01f27e4a5502de67

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-380eecfa78df6b01

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0056b49da40cfdf9

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bbf109f5be654a21

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4d2cb6c9b00b0e31

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-76be84d50332b916

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1b820a30ecfc391c

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7e36723467326b73

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c218be6566866048

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d0c503208b7d3f4e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dd8f60904812bf37

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1617667a4fad8d9e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dd9e7bc256b94cc0

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fdb2e119ee7ecb78

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e2c54a51e252ac40

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3ec408b2f80dc5b4

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fb66d37a109c5e95

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-28133a50e52eec0f

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-43098ff70717634c

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-581e4496012aeca6

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5eaa123a2f48ce62

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-953807702af813c9

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-02220d384ad3d93f

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6f51e68834c24c45

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-18213d30d08858fa

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-469c8a61355860fc

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a71bef64b9fe2967

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-377f2c3db9b9112f

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8ca417a34e759606

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fb6d00f51a39ccb6

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7aeda3b7a7a6f9b8

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7f251b085a4d0a45

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-25606858f716bd78

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ec5482567a7c9b46

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8cf7c8ccd19428a3

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8dba0b8dc3cd9324

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-680c12a93fbaaf6f

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7368aed158d66991

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a37f05d8ec9de687

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-41202831a89d8079

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e7e81242be7df819

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4fbeae2969af71d9

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8bb005f9cfe183f1

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-93f59ecef75791d2

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c170d4c18f25dfc0

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e2b5d53077478ab9

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dc1dfef40cd19d58

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ac0534995f0a6cee

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a7c1022b605366c1

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-83fccb3433407a3f

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1b7304ef6f820123

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e858a9a35b133373

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-905bf269960210a1

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ecb281fac8bdc5be

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-95386e1922ae1491

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-51275a64622df1bd

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dbd14813abfa747a

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1eb672bc5b8e1131

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b09030675a7f265d

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c9af8048d7a008c7

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1864517c8c0e86d8

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6454302e4c1cfaf5

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e2bc7c58bdfb5f2a

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1e12c0ed6eb3697e

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-df30a8a1efd1b037

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c73bdad881ab1dd7

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4569e9111c36524b

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6acf2d5084e7adb0

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-32bd38e2ca30edba

Date: unknown. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ad324147d0f61136

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-fe71fca1208951fd

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-639ac6aa968578cf

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-8b7558f7713c41db

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-529fa42a9e8251b9

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4a8cda93df9a3cc1

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f5524f4818a58a69

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-eddf168339115a67

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-152b3a444ad380c6

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4d7b50f80c4d9200

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dd09a75f09713e57

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bf1b9371a2895a20

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-66290272fdcd74a9

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d0bd9ba1b2a080df

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e97f9165d5203f8d

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-73920a7ddef6a974

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ff038349e0df58c7

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-30b141b5227b6a69

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5ac696bdeee92615

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f93efec7bb0069ba

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ca6d53e52161e748

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a0f47965f94952a4

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0472d52640ecc494

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-dc2725b9bfb59fab

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c37a4eb6f678d947

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7086140f21a0ed0a

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7aa8702f77dc9d9a

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b34244b4c79b01ba

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-1065f196a872f8a2

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c5b2a3484b585d6b

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d3b2b1b10126d871

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-77b338c3e2c5f35f

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-00e93486a7c20321

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-598058f31145e111

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ad6ca474e8bebdef

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-40ec043b2e74d17b

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c9ebd518b4e07a38

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-02bbdee1190fea91

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2a3156724b5cb434

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-aac1c5e155d691bd

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-78029f4474e1ae63

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bac3750ee65ce0e2

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-351656e92a88946b

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9241f2c0a1c364fa

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-58b6600db7300f3f

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-528da41a94880e00

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-32b6087ef728ff0a

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2429d411a9dc8d88

Date: unknown. Source: `.claude/CLAUDE.md`. Places: `.claude/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4b94e8dd8cbe221b

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-7a893144b3d692f8

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-b11ff741ab6e86cf

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f2690752ae6534da

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-915dc63a6a52eca0

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-941c33003b5ec8fa

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-9a2ff74004cf1c2f

Date: unknown. Source: `enforcements.json`. Places: `enforcements.json`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6ee579c8d1ecd3e5

Date: unknown. Source: `.claude/rules/operator-rules.md`. Places: `.claude/rules/operator-rules.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-c26924c017ec230d

Date: 2026-12-07. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `.claude/rules/operator-rules.md`, `feature-map.json`.

### operator-a29ad8fc38c8732e

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-e92c1a822ea60e46

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5a716423807f6763

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-5a8a639046cd7a4e

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `.claude/rules/operator-protections.md`, `feature-map.json`.

### operator-87c50cf5925c416f

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-6dd0cba84ffa5f03

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-005be6306ed65201

Date: unknown. Source: `.claude/rules/operator-protections.md`. Places: `.claude/rules/operator-protections.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-2756d13640151364

Date: unknown. Source: `profiles/master/CLAUDE.md`. Places: `profiles/master/CLAUDE.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-ff9173971b800381

Date: unknown. Source: `profiles/master/.claude/rules/quota-capacity.md`. Places: `profiles/master/.claude/rules/quota-capacity.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a0404945a6c7f7ce

Date: 2026-12-09. Source: `profiles/master/operator-rule-sources.md`. Places: `profiles/master/operator-rule-sources.md`, `profiles/master/CLAUDE.md`, `.claude/rules/operator-rules.md`, `feature-map.json`.

### operator-8f977f9b13216bc8

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3bc6196add2cc8b5

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-a9c1a3e241c7bc1c

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-d18e60892f24a17b

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-3df87052aaeca525

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-bcf23bdd75386c6b

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-f382a53cc72d7ecd

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-4a9bbcafdf04836e

Date: 2026-12-09. Source: `manifestos/DEVELOPMENT-MANIFESTO.md`. Places: `manifestos/DEVELOPMENT-MANIFESTO.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.

### operator-0e115b12704f88d4

Date: 2026-12-10. Source: `.claude/rules/vision-validation.md`. Places: `.claude/rules/vision-validation.md`, `profiles/master/CLAUDE.md`, `feature-map.json`.
