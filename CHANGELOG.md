# 更新记录

AI学术工作流 skills（乔淼PhD · AI学术训练营）。整个仓库一个版本号，写在 `version.json`；POPPER 按它告诉学员有没有新版、帮学员更新。

版本号怎么升：改措辞、修毛病 → 第三位（1.1.0 → 1.1.1）；加 skill、删 skill、改了 skill 的输入或产出文件 → 第二位（1.1.0 → 1.2.0）；整套推倒重来 → 第一位。新的写在最上面。

## 1.4.8（2026-12-14）

（修毛病，升第三位。）

- **`cnki detail` 给详情页链接时，验证码要让人看得见**：知网有时打开详情页也要拖拼图。以前这条路一认出验证码就报 `captcha` 退出，不把窗口提到前面、也不等，学员在 POPPER 侧栏里看不到拼图，AI 叫学员去拖、学员找不到（12-13 有一次就是这样，AI 还以为是误报）。现在：把窗口提到前面等 1 分钟，拖了就接着取；没人拖就按篇名检索、取篇名一样的那条，后面的链接不再开详情页、都这样取。篇名从本机记下的检索结果里找（`search` 搜出来的链接和篇名记在 `links.json`，最多 3000 条）；不是本机搜出来的链接没法改走检索，那一篇报原因，别的照取。
- 一批链接里有取不到的，不再整批报错：取到的照常给，取不到的在 `items` 里带 `error`。

## 1.4.7（2026-12-13）

（修毛病，升第三位。）

- **`cnki` 认得知网的新验证码**：知网改用自己的拼图验证，整页跳到 `/verify/home`，海外版的提示是英文（「Please complete security verification」）。脚本只认原来的腾讯验证码和中文提示，认不出新的，干等 30 秒后报 `layout_changed`「页面加载了但没发出检索请求」，AI 就告诉学员「知网改版了，skill 要更新」（12-11、12-13 都是这样）。现在跳到验证页、页面上有拼图滑块、或者提示里有中英文「安全验证」，都算要拖验证码：脚本把窗口提到前面等学员拖，回 `captcha`；检索、详情、下载三处都改了。
- 拖完拼图会跳回结果页，脚本再等最多 20 秒，等结果页重新发出检索请求，不再一拖完就判没发出。

## 1.4.6（2026-12-11）

（改措辞，升第三位。）

- **检索浏览器的说法跟上新版 POPPER**：外壳 1.2.0 起 POPPER 自带浏览器，`cnki`、`scholar`、`journal-rank` 打开的网页在 POPPER 侧边面板里，不用装 Chrome，配置页也没有「检索浏览器」那一行了。以前浏览器开不起来时，脚本和 SKILL.md 让学员去「AI学术环境配置 → 大家共用的 → 检索浏览器」点「打开」：那一页早改叫「工具和任务」，新外壳里也找不到这一行（12-11 有 Windows 学员照着找不到）。现在写成：到「工具和任务」，有「检索浏览器」就点「打开」，没有就退出 POPPER 再打开。
- 三个 SKILL.md 加一句：在 POPPER 里，「浏览器窗口」「弹出的窗口」就是侧边面板的标签，要登录、拖验证码时侧边面板会切过去；`pxyv-search`、`lit-pdf-zotero` 里说登录、点验证码的地方同样注明。README 外部工具表注明在 POPPER 里不用装 Chrome。

## 1.4.5（2026-11-22）

（改措辞，升第三位。）

- **用别的 skill 的脚本时，直接到同一个 skills 文件夹里找**：`lit-verify`、`lit-pdf-zotero`、`pxyv-search`、`journal-rank`、`scholar` 会用 `openalex`、`cnki`、`scholar`、`journal-rank` 自带的脚本，以前只写「用 `openalex` skill 的 `verify`」，没写脚本在哪。课程 skills 装在全局时 AI 一猜就中；装在项目文件夹里时，AI 会去整个用户目录里 `find`，macOS 上会弹「访问下载文件夹」「访问 OneDrive」之类的权限窗口。现在写明脚本是 `<本 skill 的文件夹>/../<skill 名>/scripts/<skill 名>.mjs`，那里没有就当没装，不许搜整个用户目录。

## 1.4.4（2026-11-20）

（加了输入方式，按规矩该升第二位；乔淼定这次只升第三位。）

- **`sr-search-record` 可以导入学员自己的检索结果**：学员已经在 Web of Science / Scopus 里检索过，把导出文件交给它，接着走去重、相关性排序、摘要筛选、检索记录表，不必从 OpenAlex 重检。`oa_search.py` 新加 `import` 子命令，认 WoS 纯文本（`savedrecs.txt`）、WoS 制表符分隔、Scopus CSV、RIS 四种格式；多个文件合并去重（先 DOI 再题名，同一篇留带摘要的那条）；`--also` 可把 OpenAlex 抓的 `records.csv` 并进来；按来源打印识别数和去重数（来源内、跨来源分开），在导入结果里查种子。不连网。BibTeX、Excel 读不了，会让学员重导。
- 检索来源三选一：只用 OpenAlex（照旧）/ 只用导入（跳过检索式校准，检索式和日期按学员给的写，不给标「待补」）/ 两者合并。引文追踪照旧走 OpenAlex。
- 硬约束「检索源不得写成 Scopus / WoS」改成「按实际来源如实写」：用了导入的才写 WoS / Scopus。
- 旧版 skill 没有 `import`：SKILL.md 写明这时停下、提醒更新课程 skills，不要临时写解析代码。

## 1.4.3（2026-11-10）

（修毛病，升第三位。）

- **`openalex verify` 不再把刊名里的 `&` 误报成「有出入」**：Crossref 给的篇名、刊名是网页写法（`Social Science &amp; Medicine`、`<i>…</i>`），以前原样拿去比，凡是刊名带 `&` 的都报「刊名不同」，`lit-verify` 会把它们放进「存疑」。现在先还原再比。
- **`openalex verify` 认得谷歌学术截断的篇名、刊名**：带 `…` 的原样传进去，按截断前后的几段去认（篇名至少 25 个字母数字，太短的不认），完整的写在 `match` 里，不算「有出入」。以前截断的篇名常被判成「没找到」。
- **`pxyv-search` 补 DOI 必须用 `verify`**：11-10 真跑时 AI 用 `openalex search` 搜篇名、取第一条当匹配，第一条是别的文献，那条只好标「未补全」。现在写明不要这样做，`verify` 没找到的写「未补全」、不要猜。`openalex` 的说明里也加了这一条。

## 1.4.2（2026-11-10）

（修毛病，升第三位。新加的 `--new-network`、`"刊名|ISSN"` 是可选写法，原来的用法照旧。）

- **`scholar` 每页最多 10 条（默认也是 10）**：11-09 起「被拦」的请求都是一页 20 条；11-10 在同一窗口、几秒之内对照，10 条、5 条能搜，20 条直接被拦，不登录也能搜。传了更大的 `--size` 按 10 条查，结果里 `note` 注明；`pxyv-search` 去掉「`--size 20` 一次多取」，改成每页 10 条、不够翻页。
- **`scholar` 被拦后冷却 3 小时**：这 3 小时内不再打开谷歌，直接回 `blocked`，免得每次再去让封锁更久；换了网络（比如手机热点）加 `--new-network` 跳过。提示从「至少半小时」改成「常常要几小时到一天以上，换个网络通常就能用」。起因：11-09 晚乔淼家里网络连无痕窗口也被拦了，第二天上午才恢复，换手机热点马上能搜。
- **`scholar` 同样的检索 30 分钟内不重开**：同样的词、参数、页码直接回上次的结果（`cached: true`），不再打开谷歌、不再多弹一次验证码。起因：AI 把输出截断后把同一检索又跑了一遍。
- **`scholar` 回 `captcha` 后这次不再跑谷歌学术**（多半没人在电脑旁，再跑还要等 3 分钟）；开始检索前提醒用户留在电脑旁点验证码。
- **`journal-rank` 可以写 `"刊名|ISSN"`**：ISSN 查不到自动改按刊名查。只出电子版的刊（BMC、Frontiers、MDPI 等）按 ISSN 常常一条都查不到，以前只传 ISSN 会把 SSCI 期刊误报成查不到（11-10 实测：40 本里 21 本按 ISSN 查不到，按刊名查到其中 10 本）。`pxyv-search` 按期刊级别筛时改成这样传。
- **`pxyv-search` 改用 OpenAlex 时多搜一轮上位词**：OpenAlex 搜不到付费文章的正文，篇名、摘要里没有检索词的付费文章会漏掉（11-10 对照：谷歌学术前 40 条里 12 篇付费，OpenAlex 同一检索式只搜中 4 篇）；报告里要写明付费文章可能漏掉一些。

## 1.4.1（2026-11-09）

（修毛病，升第三位。）

- **`pxyv-search` 英文检索顺序写死**：每个检索式先跑 `scholar`，只有没装或搜不成才用 `openalex`，不能因为方便跳过谷歌学术。起因是 1.4.0 真跑时 AI 没试谷歌学术，直接用了 OpenAlex。去掉「所有可用工具各检索一遍」；自带 Web Search 改成最后手段；报告要写明每个库搜成了没有。

## 1.4.0（2026-11-09）

（加了 skill，升第二位。11-03 定的「检索 skill 重做留在 1.2.x」已经过时，乔淼 11-09 定了改向，接着往下加。配合 POPPER 内容 1.6.2。）

- **新加 `scholar`：谷歌学术检索**。关键词、作者、刊名、年份、精确短语、只搜篇名；被引数；「谁引了这篇」；导出 BibTeX 或进 Zotero。不用账号，自带脚本，和 `cnki`、`journal-rank` 共用单独的浏览器窗口；每页隔 5–10 秒，一小时最多 60 页，遇到验证码请用户点，不破解。从头写，没有用 cookjohn/gs-skills 的代码。
- **新加 `openalex`：英文文献公开接口**。检索、按 DOI 或篇名核对（对上 / 有出入 / 没找到，会报撤稿）、被引数、引用链。OpenAlex 用不了退到 Crossref，引用链退到 Semantic Scholar；不用浏览器，key 可填可不填。
- **`pxyv-search` 英文检索改用 `scholar`，上不去谷歌时用 `openalex`**；可以按期刊级别筛（`journal-rank`），报告写明这不等于 Web of Science / Scopus 检索结果。不再用 `gs-*`、`sd-*`、`wos-*`。
- **`lit-verify` 英文验真改用 `openalex` 的 `verify`**，再用 `scholar` 补查。
- **`cnki` 加 `download`：下载中文 PDF**。在学员自己登录的浏览器窗口里，走知网自己的下载链接，一次最多 20 篇、一小时最多 40 篇；要登录就请用户登录，要付费、没权限就列出来，什么都不点，不绕过。
- **`lit-pdf-zotero` 英文 PDF 优先 `scansci-pdf`，中文用 `cnki` 的 `download`**，不再写 `sd-download`、`wos-download`、`cnki-download`。

## 1.3.1（2026-11-07）

- **`sr-search-record` 在 Mac 的 AI 沙箱里检索不再断**：以前 `oa_search.py` 用 Python 自带的 urllib 联网，每次请求完就断开连接；POPPER 交给 Claude Code 的任务在沙箱里跑，联网要过沙箱的代理，代理会把还没转完的数据丢掉，报 `IncompleteRead`，重试 5 次都一样，检索跑不起来。现在改成保持连接、多次请求共用一条连接（照旧沿用系统代理设置），OpenAlex 和 Europe PMC 都是。11-07 在沙箱里实测 probe、recall、fetch（754 条翻页）、cite、epmc 都正常。
- **`cnki`、`journal-rank` 在 AI 沙箱里能用了（配合 POPPER 内容 1.5.2）**：Mac 上 AI 在沙箱里开不起查知网、查期刊用的浏览器（建不了 `~/.cnki-skill/`，Chrome 起来就退），一律回 `no_browser`。现在 POPPER 在沙箱外替它开好，脚本先等两三秒连上就用；查询记录写不了 `~/.cnki-skill` 时改写临时文件夹；实在开不起来，提示用户到 POPPER「AI学术环境配置 → 大家共用的 → 检索浏览器」点「打开」。SKILL.md 里 `no_browser` 的处理改成：照原样告诉用户、等用户开好再试，不要自己开浏览器、改端口、杀进程。自己在终端里跑跟以前一样。

## 1.3.0（2026-11-05）

（改了 skill 读的文件位置，按规矩升第二位。配合 POPPER 内容 1.5.1。）

- **MinerU 文字稿换地方**：POPPER 的 MinerU 工具从内容 1.5.1 起，把文字稿放在 PDF 所在文件夹下的 `MinerU文字稿/` 里，和 PDF 同名。比如 `文献/PDF/Smith2020.pdf` 的文字稿在 `文献/PDF/MinerU文字稿/Smith2020.md`。以前统一放 `文献/全文/`，那里已经转好的照旧认。
- 读全文先找文字稿的 15 个 skill 都改成先找新位置、再找旧位置：`knowledge-module-gen`、`critical-paper-reading`、`model-paper-deconstruct`、`review-synthesis`、`review-draft`、`review-draft-assembly`、`methods-map`、投稿与审稿 7 个，还有 `academic-project-init` 的「文件放哪」表。README 依赖表同步改。

## 1.2.1（2026-11-03）

（加了 skill，按规矩该升第二位；乔淼 11-03 定：这一轮检索 skill 重做都留在 1.2.x。）

- **新加 `journal-rank`：查英文期刊级别**。输入刊名或 ISSN（一次可以几本），回收录库（SCIE / SSCI / AHCI / ESCI / EI）、影响因子、JCI、JCR 学科和分区、分区、年发文量、综述占比、OA 占比、自引率、出版社。
  - 数据来自 iJournal（投必得学术），不用登录。网站把数据加密传输，脚本不碰它的接口，在单独的浏览器窗口里打开查询页、读页面显示出来的结果；和 `cnki` 共用一个浏览器窗口。
  - 每页隔 2–4 秒，一小时最多 120 页；查不到时给名字相近的候选，不拿相近的顶替。
- `lit-pyramid`：Key Texts 的期刊位次依据，英文期刊用 `journal-rank` 查。

## 1.2.0（2026-11-02）

起因：学员装的知网 skill（cookjohn/cnki-skills）作者 3 月后没再更新，要装 Chrome DevTools MCP，国内站证书出错就用不了，被拦、要验证码时只会说「失败」。

- **新加 `cnki`：自己的知网 skill**。随 skill 附脚本 `scripts/cnki.mjs`（只要 Node.js 18 以上，不装 npm 包、不装 MCP）：自己开一个单独资料的 Chrome（没有就用 Edge），在知网页面里调用知网自己的检索和导出接口。
  - 能做：检索（字段、年份、CSSCI / 北大核心等、只要学术期刊、翻页）；按篇名核对一篇是否真实存在并比对作者 / 年份 / 刊名（`verify`）；取题录详情；导出 RIS 或进 Zotero；自检。
  - 国内站打不开（证书错等）自动换海外版；每次请求随机隔 2–5 秒、一小时最多 150 次；遇到验证码把窗口提到前面等学员拖，不自动破解。
  - 每次回一段 JSON，`status` 说清是成功、没查到、要拖验证码、被拦、查太多、打不开还是知网改版了，调用它的 skill 按状态决定等人还是换来源。
  - 从头写的，没有复制原仓库的代码（原仓库没有开源许可证）。
- `lit-verify` 中文条目改用 `cnki` 的 `verify`；`pxyv-search` 知网检索改用 `cnki` 的 `search`；`lit-pdf-zotero` 中文被引数改用 `cnki`。中文 PDF 下载仍沿用原来的方式。
- README「依赖与降级」：知网一行改成 Node.js + Chrome。

## 1.1.4（2026-10-31，没有单独发布，随 1.2.0 一起发）

起因：学员 10-30 跑「文献搜索全流程」，选了中英混合，入库的却全是英文；Zotero 里有一条点开就「找不到文件」，还多了一条「误匹配附件」。

- **知网用不了时，中文文献换个地方核对**（`lit-verify`）：以前中文只认知网详情页，知网要登录、出验证码、连不上，中文候选就全卡在「待核」。现在按顺序换万方 / 维普详情页 → 期刊官网 → DOI，有一个来源的标题、作者、期刊、年份对得上就算通过，报告里单列「替代核查」。都查不到的照样剔除，不放松。
- **选了中英混合，就不能拿英文补中文**（`literature-search`）：某种语言验真后不够，停下来告诉你只核实了几条、卡在哪，让你选补搜、登录知网再验，还是接受少一些；总数不够就照实交少的。快速模式不为这个停，但照样不补，在「我替你做的决定」和报告开头写明。每阶段和最终报告都写语言分布。
- **Zotero 附件三查**（`lit-pdf-zotero`）：入库后不光看有没有附件记录，还要确认本机文件真的在、PDF 第一页真是这篇。空附件、抓错的 PDF 删掉那条附件（进 Zotero 回收站）再挂对的，不再改名留着；报告的「PDF 附件」只写四种状态。空附件多的提醒看 Zotero 网盘是不是满了。

## 1.1.3（2026-10-27）

- **投稿与审稿 7 个 skill 的说明写完整了**：`submission-task-intake`、`manuscript-diagnosis`、`manuscript-revision`、`journal-requirements-check`、`submission-package-preparation`、`review-response-planning`、`review-revision-response` 的 description 改成和其他 skill 一样：写清做什么、产出什么、交给下一步哪个 skill，加上「Trigger on：」触发例句，AI 更容易在该用的时候想到它们。
- **正文不再用 s01–s07 编号**：互相指代一律写 skill 名；去掉「入口卡」「工作台外」「精加工过」等只有开发时才懂的说法。旧编号在每个 SKILL.md 开头「工作流位置」里留一处对照，老工作台按编号调用仍能对上。方法本身没改，各 skill 的方法版本不变。
- **修了 `critical-paper-reading` 的 description**：里面有个英文冒号「Trigger on: 」，严格的 YAML 解析（比如 Codex）会读错，改成中文冒号。
- **README 加「依赖与降级」**：本库用到、但要另装的工具（知网 / WoS / ScienceDirect / Google Scholar 检索 skills、scansci-pdf、Zotero 服务、OpenAlex key、pandoc、skill-creator、MinerU）从哪装、哪些 skill 用、没装时会怎样。
- **加 skill 体检脚本和自动检查**：`python3 scripts/validate_skills.py` 检查 frontmatter、name 和文件夹是否一致、description 长度和触发例句、`version.json` 名单、CHANGELOG 版本、README 里的数量和链接、引用的 skill 是否存在、旧编号是否回潮；GitHub 上每次推送自动跑一遍（`.github/workflows/validate-skills.yml`）。

## 1.1.2（2026-10-24）

- **更多 skill 读全文先找 MinerU 文字稿**：`review-synthesis`（证据综合逐篇读全文；有文字稿的算拿到全文 `evidence_level = fulltext`）、`methods-map`（逐篇扫描方法），以及投稿返修的 7 个 skill（`submission-task-intake`、`manuscript-diagnosis`、`manuscript-revision`、`journal-requirements-check`、`submission-package-preparation`、`review-response-planning`、`review-revision-response`）回原文核对文献时，`文献/全文/<同名>.md` 有就读它，页码按 `<!-- 第 N 页 -->`（有印的页码用印的）。

## 1.1.1（2026-10-24）

- **读全文先找 MinerU 转好的文字稿**：POPPER 内容 1.2.3 起「读文献」里有 MinerU 工具，能把 PDF（包括扫描版、带回归表的）转成 `文献/全文/<和 PDF 同名>.md`，每页开头标 `<!-- 第 N 页 -->`（页面上印的页码不一样时标成 `<!-- 第 N 页 · 印的页码 X -->`，引用写印的页码）。`knowledge-module-gen`、`critical-paper-reading`、`model-paper-deconstruct`、`review-draft`、`review-draft-assembly` 读一篇的全文时，有这个文件就读它（页码按标记），没有照旧读 PDF；`academic-project-init` 的「文件放哪」表加了 `文献/全文/` 一行。没装 MinerU 的不受影响。

## 1.1.0（2026-10-23）

- **文献入库跟上新版 Zotero 服务**：zotero-mcp 从 0.15 起改了工具名（比如 `zotero_add_from_file` 改成 `zotero_add_item`）。`lit-pdf-zotero`、`critical-paper-reading`、`review-synthesis`、`sr-search-record` 里写成新名字，旧名放在括号里，装新版、旧版 Zotero 服务的都能用。
- **入库后核对 PDF 附件**（`lit-pdf-zotero`）：旧版 Zotero 服务传 PDF 附件会失败，却说已经传好了。现在入库后会查条目下面是不是真有 PDF，没有就补传，还传不上就在入库报告里写明「PDF 没传上」。

## 1.0.0（2026-10-19）

POPPER 正式发布时的那一套，共 44 个 skill：选题、文献搜索、文献分析、研究设计、数据分析、全文初稿，综述文章，期刊投稿与审稿返修。许可证 CC BY-NC 4.0。
