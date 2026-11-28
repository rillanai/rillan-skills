# Changelog

## [1.3.0](https://github.com/rillanai/rillan-skills/compare/v1.2.1...v1.3.0) (2026-11-28)


### Features

* **go:** add audit inventory and accounting script ([bdd3eea](https://github.com/rillanai/rillan-skills/commit/bdd3eea07aaded2b8f2491cdee60d0cf045e8371))
* **go:** add audit inventory and accounting script ([8757e23](https://github.com/rillanai/rillan-skills/commit/8757e23aa8d5c6fc951d70b96517627b449d1f47))
* **go:** apply shared discovery skips and --exclude to inventory ([a326a21](https://github.com/rillanai/rillan-skills/commit/a326a21cdb78baf833c86bb20d9716443fbf7730))
* **helm:** add lint, render and validate script ([65e122f](https://github.com/rillanai/rillan-skills/commit/65e122f0789d26de3bd89f48ef8d266e42bba837))
* **helm:** add lint, render and validate script ([98eda7a](https://github.com/rillanai/rillan-skills/commit/98eda7adb91fe94ee9a0fa6ec61e4c1e90408176))
* **helm:** apply shared discovery skips and --exclude in render_validate ([75b1d3d](https://github.com/rillanai/rillan-skills/commit/75b1d3d94063f076e027c925163fc4289188011d))
* **install:** install OpenCode packs to the shared .agents/skills ([d36a916](https://github.com/rillanai/rillan-skills/commit/d36a916f983c628b524a4f334242686461071b96))
* **install:** native skill paths for Codex and OpenCode, add Copilot ([06c774e](https://github.com/rillanai/rillan-skills/commit/06c774edab4b0d5f47c3a45129ef65ee87abcc4b))
* **install:** native skill paths for Codex and OpenCode, add Copilot ([a9ed1f2](https://github.com/rillanai/rillan-skills/commit/a9ed1f222ea486b221fce77950e6d1b80c34a043)), closes [#23](https://github.com/rillanai/rillan-skills/issues/23)
* **install:** ship per-pack helper scripts ([56c8bed](https://github.com/rillanai/rillan-skills/commit/56c8bedd37a18aece89dd9509bf11aec855d2fe1))
* **install:** ship per-pack helper scripts ([77e8370](https://github.com/rillanai/rillan-skills/commit/77e8370154fb963684fd31a5e689a228c8ee589a))
* **install:** stamp packs with the release version in skill.lock.yaml ([11b896d](https://github.com/rillanai/rillan-skills/commit/11b896d019ca6bf4e5a1096860126d53aeef64ba))
* **install:** stamp packs with the release version in skill.lock.yaml ([9fd9b67](https://github.com/rillanai/rillan-skills/commit/9fd9b6706018d8bc99c1b661742e7b1aa16a1638))
* **kubernetes:** add render-and-validate script ([4d57584](https://github.com/rillanai/rillan-skills/commit/4d5758432f8a20e5442024a2177cc0c956b83983))
* **kubernetes:** add render-and-validate script ([d208d57](https://github.com/rillanai/rillan-skills/commit/d208d57efe54c16380d34fc09d30b3b6176aba17))
* **kubernetes:** glob --exclude and Go-ignored default skips ([b6f998c](https://github.com/rillanai/rillan-skills/commit/b6f998c1bd6ffa6bfca4fb2e2460b358dc738501))
* **operator:** add audit inventory script ([#45](https://github.com/rillanai/rillan-skills/issues/45)) ([979ade5](https://github.com/rillanai/rillan-skills/commit/979ade5a65225158f4d3722d85b0dd8766f53f7c))
* **python:** add audit inventory and accounting script ([06b33e0](https://github.com/rillanai/rillan-skills/commit/06b33e01ee76d596e38de5df7a68a6ea11e1e5af))
* **python:** add audit inventory and accounting script ([738b85f](https://github.com/rillanai/rillan-skills/commit/738b85f709f1148c47e619ef28503ee7e22c0eda))
* **rust:** add audit inventory, accounting and unsafe/async tallies script ([#46](https://github.com/rillanai/rillan-skills/issues/46)) ([abfcbe8](https://github.com/rillanai/rillan-skills/commit/abfcbe881b32e6920bedac7aa84cec7da918193a))
* **terraform:** add audit inventory script ([#44](https://github.com/rillanai/rillan-skills/issues/44)) ([a4125da](https://github.com/rillanai/rillan-skills/commit/a4125daf8c599bbcd613a2a1ec695daf582e4cfd))


### Bug Fixes

* **adr:** add host fallbacks per the skill portability guidance ([28db3df](https://github.com/rillanai/rillan-skills/commit/28db3dfe968d50af044e398ba8d5975a61e15e1b))
* **adr:** add host fallbacks per the skill portability guidance ([0f4198d](https://github.com/rillanai/rillan-skills/commit/0f4198d96e9624c46d7588f79e5fcdc149f38e6e))
* **cicd:** add host fallbacks per the skill portability guidance ([641d5c6](https://github.com/rillanai/rillan-skills/commit/641d5c6e7ccb362a761d7cc1e168039781bdd271))
* **cicd:** add host fallbacks per the skill portability guidance ([3ba55af](https://github.com/rillanai/rillan-skills/commit/3ba55af6e403311538e4e2ded3b38d5017747c75))
* **deps:** bump all tool dependencies to clear reported CVEs ([6a50ddd](https://github.com/rillanai/rillan-skills/commit/6a50dddd7e158252dd4928c7f041b1ad464abbe3))
* **deps:** bump all tool dependencies to clear reported CVEs ([f7a7b35](https://github.com/rillanai/rillan-skills/commit/f7a7b3512275ed3ea5c903311bfe00bc16184d05))
* **detect:** ignore test fixtures, testdata and .claude when detecting packs ([f3775b6](https://github.com/rillanai/rillan-skills/commit/f3775b68667540d59eab3c54e552f8173cc97847))
* **docker:** add host fallbacks per the skill portability guidance ([a2b0296](https://github.com/rillanai/rillan-skills/commit/a2b0296e2c1e6bb46348f034cc6690de5ecede54))
* **docker:** add host fallbacks per the skill portability guidance ([3b87404](https://github.com/rillanai/rillan-skills/commit/3b8740465060b137e9ce19f19cf9a9654a52b8b1))
* **go:** add host fallbacks per the skill portability guidance ([#30](https://github.com/rillanai/rillan-skills/issues/30)) ([29e7a2e](https://github.com/rillanai/rillan-skills/commit/29e7a2edc730c99604748b7e09e402215e5548e7))
* **go:** address Copilot review ([97aa303](https://github.com/rillanai/rillan-skills/commit/97aa303fd2637cec2e4b08bcacdc43c6d99f58c7))
* **go:** relate paths across Windows drives and detect NUL GOMOD ([d7d267b](https://github.com/rillanai/rillan-skills/commit/d7d267b047d81db062d01ccdf43f340e46bf462b))
* **helm:** add host fallbacks per the skill portability guidance ([#31](https://github.com/rillanai/rillan-skills/issues/31)) ([f265e74](https://github.com/rillanai/rillan-skills/commit/f265e74f1f91d83a87cc73306ec47920d6c89147))
* **helm:** address Copilot review ([9f4bea0](https://github.com/rillanai/rillan-skills/commit/9f4bea074a666153da0b5c7bb7beb11f077eb71c))
* **helm:** harden render_validate against argument injection ([1e0df79](https://github.com/rillanai/rillan-skills/commit/1e0df7939d967c83b4406715e9139c40c52920ef))
* **install:** address Copilot review of skill.lock.yaml ([6b3845d](https://github.com/rillanai/rillan-skills/commit/6b3845d64684833871a1fd5afb43c0d73a6e907f))
* **kubernetes:** add host fallbacks per the skill portability guidance ([#32](https://github.com/rillanai/rillan-skills/issues/32)) ([68324a2](https://github.com/rillanai/rillan-skills/commit/68324a211d4c6f3481db1484b12e1755c3c96140))
* **kubernetes:** address Copilot review ([d0b20f3](https://github.com/rillanai/rillan-skills/commit/d0b20f3dacc4d32d98c1b9811f6d86bf1ab2da31))
* **kubernetes:** keep dash-prefixed paths out of tool argv ([98131e6](https://github.com/rillanai/rillan-skills/commit/98131e6cebb29c0ed38917a9464022c88c3e82a3))
* **operator:** add host fallbacks per the skill portability guidance ([#33](https://github.com/rillanai/rillan-skills/issues/33)) ([2822af5](https://github.com/rillanai/rillan-skills/commit/2822af55fe1d0a33d26b4a61eb91c2e0808e7a84))
* **planning:** add host fallbacks per the skill portability guidance ([dc05c5c](https://github.com/rillanai/rillan-skills/commit/dc05c5c90a7114d48d0efabd8df8ede7d7098c47))
* **planning:** add host fallbacks per the skill portability guidance ([11c67f9](https://github.com/rillanai/rillan-skills/commit/11c67f9c5e049cf019e09152065fb5579b7f4a94))
* **python:** add host fallbacks per the skill portability guidance ([#35](https://github.com/rillanai/rillan-skills/issues/35)) ([ee7a6ef](https://github.com/rillanai/rillan-skills/commit/ee7a6ef09c6b85c30fe64cc0d8ddca7b1be9e92c))
* **python:** address Copilot review ([8981ec6](https://github.com/rillanai/rillan-skills/commit/8981ec6a9bc072e47f18aaa44a47c21106968197))
* **python:** adopt shared discovery skips in inventory script ([e05f113](https://github.com/rillanai/rillan-skills/commit/e05f1132f18fd535dd3afa128daaa01c5e41c3ea))
* **python:** resolve walk-error paths before relativizing ([3dbefa5](https://github.com/rillanai/rillan-skills/commit/3dbefa5b298f2e1663c9cc5ea1a8478a4356c77d))
* **rfc:** add host fallbacks per the skill portability guidance ([85dc502](https://github.com/rillanai/rillan-skills/commit/85dc5024e4ae6b5df280bd66347d2dc7c9afb5ed))
* **rfc:** add host fallbacks per the skill portability guidance ([7ac444c](https://github.com/rillanai/rillan-skills/commit/7ac444c676deb63172fbc4c93f127e04bfac3b8f))
* **rust:** add host fallbacks per the skill portability guidance ([#37](https://github.com/rillanai/rillan-skills/issues/37)) ([7fa69ee](https://github.com/rillanai/rillan-skills/commit/7fa69ee381f0ca6a78543a717e1fd058a9e58b12))
* **security:** add host fallbacks per the skill portability guidance ([289c02f](https://github.com/rillanai/rillan-skills/commit/289c02f40a511454f5744454cbd9a778c4754940))
* **security:** add host fallbacks per the skill portability guidance ([610f9a5](https://github.com/rillanai/rillan-skills/commit/610f9a52c9326cbd68bba8570d4f86c1226bf867))

## [1.2.1](https://github.com/rillanai/rillan-skills/compare/v1.2.0...v1.2.1) (2026-11-28)


### Bug Fixes

* **deps:** bump go directive to 1.26.11 for stdlib vulnerability fixes ([f957482](https://github.com/rillanai/rillan-skills/commit/f95748248f3255b123b1fd42b4fcf3b222c04d12))
* **install:** never overwrite or delete skills rillan-skills did not install ([5ddacef](https://github.com/rillanai/rillan-skills/commit/5ddacef523907d0ff9c4bc8f564ddd9953aa663a))
* **install:** never overwrite or delete skills rillan-skills did not install ([13e7124](https://github.com/rillanai/rillan-skills/commit/13e71242225fb6b1a35a0f107699730f2920bcf3))

## [1.2.0](https://github.com/rillanai/rillan-skills/compare/v1.1.0...v1.2.0) (2026-06-30)


### Features

* **cli:** add self-upgrade and skills-update commands ([a0199f1](https://github.com/rillanai/rillan-skills/commit/a0199f1ab711cbc397c83e14881a59e7d32637b0))
* **cli:** add self-upgrade and skills-update commands with y/N prompts ([5d2bbd5](https://github.com/rillanai/rillan-skills/commit/5d2bbd53243448e95eee4b380d1c6b8a551cb114))
* **socratic:** add thinking-guardrails skill and wire depth gates across skills ([4771b54](https://github.com/rillanai/rillan-skills/commit/4771b54ebf592d41c961f7c3f25bd813cdbb1695))
* **socratic:** add thinking-guardrails skill and wire depth gates across skills ([dea964b](https://github.com/rillanai/rillan-skills/commit/dea964b46289939e2ddb6b11206d00dcb68a6a51))
* **socratic:** make gating depth tunable per risk with memory persistence ([593f5f1](https://github.com/rillanai/rillan-skills/commit/593f5f11e922387e9ae811fd7c6397590bf19b21))
* **socratic:** make gating depth tunable per risk with memory persistence ([e78ff38](https://github.com/rillanai/rillan-skills/commit/e78ff3838dfbfe5c49ce77deb0fd21ea785c6828))

## [1.1.0](https://github.com/rillanai/rillan-skills/compare/v1.0.0...v1.1.0) (2026-06-26)


### Features

* add --global install mode with per-tool paths and install manifest ([755be36](https://github.com/rillanai/rillan-skills/commit/755be36161f6371714823c4a04f58e2abd1d4382))
* **go:** add fuzzing + parallel-by-default testing and modernize Go skills ([a4d2d11](https://github.com/rillanai/rillan-skills/commit/a4d2d1106ee1a9117bcf25b77565350e5f5b0e83))
* make code/infra skills graphify-aware when a graph is present ([#6](https://github.com/rillanai/rillan-skills/issues/6)) ([39274a5](https://github.com/rillanai/rillan-skills/commit/39274a5c7d0dd0a99b32ec16194e3d95a80043c9))
* modernize Go/Operator skills and split Terraform into core + hcp-terraform overlay ([55084da](https://github.com/rillanai/rillan-skills/commit/55084da5884801697d7f03dd913d28880b5f7766))
* **operator:** prefer ValidatingAdmissionPolicy and modernize controller-runtime guidance ([f3d5850](https://github.com/rillanai/rillan-skills/commit/f3d585084c0326693dc3cc38e4af641ca1e9d477))
* **terraform:** split HCP/TFC specifics into a hcp-terraform overlay ([fbff610](https://github.com/rillanai/rillan-skills/commit/fbff610f918188f6a0c9c5c0599633b139683e36))


### Bug Fixes

* address PR review — manifest path safety, downgrade guard, schema check ([558a697](https://github.com/rillanai/rillan-skills/commit/558a6975018f61c90df4a98d4221d76e9907b5d9))
* **terraform:** address Copilot review on hcp-terraform overlay ([cdb93b2](https://github.com/rillanai/rillan-skills/commit/cdb93b272f13e97549205a39078158b74088980a))

## 1.0.0 (2026-06-25)


### Features

* fan-out skill architecture, dep refresh, and release pipeline ([4fc2da7](https://github.com/rillanai/rillan-skills/commit/4fc2da7cd182ed4acddebba1a6c2b9d7f9c3d547))
* fan-out skill architecture, dep refresh, and release pipeline ([c1171ee](https://github.com/rillanai/rillan-skills/commit/c1171eea9c1e88933228a3150f2547a45e2f42d6))
