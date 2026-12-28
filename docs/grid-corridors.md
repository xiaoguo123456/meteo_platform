# 全国输电通道核查台账

核查日期 2026-12-28。共 72 条模型通道，含省内断面、多工程合并通道和等值联络。断面估算 40 条、公开容量 23 条、通道估算 6 条、工程合计 2 条、参考估算 1 条。共引用 110 份公开资料。

所有功率均为 MW。旧值和基准均按表内正向。正反向限额是没有分时资料时的推演值。工程额定容量不代表当小时可用能力。点击资料编号可查看原文，发布日期和标题见文末。

- **正向调节段**仅对已有同方向功率记录的通道开放。表中正向模型限额含调节段，常态限额、调节上限及来源见核查说明。
- **公开容量与工程合计**取公开设计、额定或输送能力。合计值未验证能否同时送满。限额待核项目按零限额起算。
- **参考估算**采用同组容量差额、近似满功率记录、同类工程或建设期目标。具体推算见每行。
- **断面估算与通道估算**沿用可追溯的历史模型基准。来源只证明相关工程、区域网架或背景，不能证明表中估值。不按电压、变压器容量、全省送电规模或某次支援计划直接换算单条线路限额。
- **未核参数**沿用 07024bc 中的 GridCorridor 情景参数。未单独核实的反向容量、线损、爬坡和最低比例沿用该版。 相邻等值断面可能共享网架，禁止把全表容量加总当作全国可传输功率。

[下载 CSV 表格](grid-corridors.csv) · [运行资料、模型和验证方法](grid-panorama.md) · [调度参数原表](../backend/app/grid/corridor_reference.json)

| 序号 | 通道 | 容量依据 | 旧值 | 基准 | 正向限额 | 反向限额 | 核查及估算说明 | 资料 |
|---:|---|---|---:|---:|---:|---:|---|---|
| 1 | 新疆东/南疆↔乌昌/准东750kV断面 | 断面估算 | 17500 | 17500 | 12250 | 7350 | 乌北至吐鲁番至哈密工程仅覆盖区内网架的一部分，保留多回线合并估值。 基准沿用原模型。 | [S01](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_179457.htm) |
| 2 | 甘肃河西走廊→兰白750kV断面 | 断面估算 | 15000 | 15000 | 10500 | 3500 | 河西第三回加强工程可核，河西至兰白的同时送出限额未披露。 基准沿用原模型。 | [S02](https://www.nea.gov.cn/2019-12/31/c_138669357.htm) |
| 3 | 蒙西西部基地→呼包负荷断面 | 断面估算 | 18000 | 18000 | 12600 | 5600 | 2020 年呼丰、呼包断面极限最高分别为 8200、5200 MW。边界与西部基地至呼包不同，保留原估值。 | [S104](https://www.impc.com.cn/content/2025-01/11/content_1096678.html) [S03](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375769.htm) |
| 4 | 江苏苏北→苏南过江500kV断面 | 断面估算 | 19000 | 19000 | 13300 | 8400 | 江苏披露 8 个交直流过江通道合计近 25000 MW，范围包含直流。模型为 500 kV 等值断面，保留原估值。 | [S101](https://www.jiangsu.gov.cn/art/2025/9/12/art_88959_11639580.html) [S04](https://www.nea.gov.cn/2018-08/30/c_137430627.htm) [S110](https://jsb.nea.gov.cn/dtyw/tz/202606/t20260603_302444.html) |
| 5 | 广东东西两翼海风→珠三角断面 | 断面估算 | 20000 | 20000 | 14000 | 7000 | 南方电网披露东翼、西翼送出能力分别为 15500、16000 MW，未提供同时送出限额。扩建目标和两翼之和均未计入。 | [S102](https://www.csg.cn/xwzx/2025/2025gsyw/202504/t20250408_346656.html) [S05](http://zfxxgk.nea.gov.cn/2020-09/22/c_139573229.htm) |
| 6 | 昌吉—古泉 ±1100kV 特高压直流 | 公开容量 | 11200 | 12000 | 9120 | 0 | 准东至皖南工程额定输送容量，采用昌吉和古泉换流站口径。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S06](http://zfxxgk.nea.gov.cn/2021-08/02/c_1310375759.htm) [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 7 | 哈密南—郑州 ±800kV 特高压直流 | 公开容量 | 7600 | 8000 | 6080 | 0 | 哈密南至郑州单项输电容量，与青豫合计 16000 MW 交叉核对。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S07](http://zfxxgk.nea.gov.cn/2020-09/07/c_139420066.htm) [S08](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687222.htm) [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 8 | 哈密—重庆 ±800kV 特高压直流 | 公开容量 | 7600 | 8000 | 6080 | 0 | 采用哈密至重庆投产额定容量，送端巴里坤、受端渝北。 | [S09](https://www.nea.gov.cn/20250615/feb7d39fcfb446d698031ac7b41023e9/c.html) [S10](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202310/t20231017_1043318.html) [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 9 | 酒泉—湖南 ±800kV 祁韶特高压直流 | 公开容量 | 6800 | 8000 | 6080 | 0 | 酒泉至湖南设计容量。2021 年披露的当时最大运行功率约 5500 MW，另有历史调减至 3000 MW 的记录，均不外推至当前时点。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S11](http://zfxxgk.nea.gov.cn/2021-08/10/c_1310376616.htm) [S12](https://www.nea.gov.cn/2020-04/29/c_139017274.htm) |
| 10 | 陇东—山东 ±800kV 特高压直流（2025投运） | 公开容量 | 7200 | 8000 | 8000 | 0 | 甘肃能源监管办公布的陇电入鲁工程额定容量。 正向常态 6080 MW，历史记录支持的调节上限 8000 MW。 | [S13](https://www.nea.gov.cn/20260206/db982c437f3d40ed9ab274fe9b18a389/c.html) |
| 11 | 青海—河南 ±800kV 绿电特高压直流 | 公开容量 | 6500 | 8000 | 6080 | 0 | 青豫直流额定容量，搭送甘肃电力不重复增加容量。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S14](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375770.htm) [S08](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687222.htm) |
| 12 | 宁东—山东 ±660kV 直流 | 公开容量 | 3800 | 4000 | 4000 | 0 | 银东直流工程容量，另有达到 4000 MW 的历史送电记录。 正向常态 3040 MW，历史记录支持的调节上限 4000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S15](https://www.nea.gov.cn/2014-04/18/c_133271847.htm) [S16](https://www.nea.gov.cn/2019-07/11/c_138218117.htm) |
| 13 | 灵州—绍兴 ±800kV 特高压直流 | 公开容量 | 7200 | 8000 | 8000 | 0 | 宁夏能源监管办公布迎峰度夏多日满功率运行，按额定 8000 MW 开放调节段。 正向常态 6080 MW，历史记录支持的调节上限 8000 MW。 | [S107](https://xbj.nea.gov.cn/dtyw/hyxx/202508/t20250808_285496.html) [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S17](http://zfxxgk.nea.gov.cn/2021-07/15/c_1310375755.htm) [S18](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375771.htm) |
| 14 | 宁夏—湖南 ±800kV 沙戈荒特高压直流（2025投运） | 公开容量 | 7200 | 8000 | 6080 | 0 | 采用宁电入湘投产双极额定容量，区别于分阶段投运时的送电能力。 | [S19](https://www.gov.cn/yaowen/tupian/202508/content_7037276.htm) [S20](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202310/t20231018_1043469.html) [S109](https://xbj.nea.gov.cn/dtyw/hyxx/202508/t20250819_285927.html) |
| 15 | 陕北—湖北 ±800kV 特高压直流 | 公开容量 | 7200 | 8000 | 6080 | 0 | 2024 年可靠性年报列陕武直流额定输送容量 8000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S105](https://www.ndrc.gov.cn/fggz/zcssfz/dffz/202103/t20210331_1271372.html) [S21](http://zfxxgk.nea.gov.cn/2021-07/13/c_1310375910.htm) |
| 16 | 陕北—安徽 ±800kV 特高压直流 | 公开容量 · 限额待核 | 7200 | 8000 | 0 | 0 | 安徽省政府确认 2026 年 6 月 30 日投运。设计容量 8000 MW，年送电预期不作实绩。运行限额待核，仅按明确分时限额启用。 | [S22](https://www.gov.cn/lianbo/difang/202403/content_6939593.htm) [S23](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202406/t20240624_1078790.html) [S24](https://www.nea.gov.cn/20260109/4146a7fda38444b0be9635f0d96aeb8f/c.html) [S108](https://www.ah.gov.cn/zwyw/jryw/565525591.html) |
| 17 | 上海庙—山东 ±800kV 特高压直流 | 公开容量 | 9000 | 10000 | 7600 | 0 | 2024 年可靠性年报列昭沂直流额定输送容量 10000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S25](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201506/t20150616_303745.htm) [S26](https://www.nea.gov.cn/2018-04/28/c_137143325.htm) [S27](http://zfxxgk.nea.gov.cn/2023-07/20/c_1310762234.htm) |
| 18 | 锡盟—泰州 ±800kV 特高压直流 | 公开容量 | 9000 | 10000 | 7600 | 0 | 锡盟至泰州设计能力。送端锡林郭勒盟按模型原等值节点归集。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S27](http://zfxxgk.nea.gov.cn/2023-07/20/c_1310762234.htm) [S28](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201506/t20150618_304023.htm) |
| 19 | 蒙西—冀北/京津唐 1000kV/500kV 东送通道 | 断面估算 | 13000 | 13000 | 8840 | 2720 | 蒙西至天津南与京津唐交流交换合并估算。新建蒙西至京津冀 8000 MW 直流为独立工程，未计入。 | [S103](https://www.impc.com.cn/content/2025-12/30/content_1144332.html) [S29](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201411/t20141103_291053.htm) [S30](https://www.nea.gov.cn/2022-07/13/c_1310640952.htm) |
| 20 | 蒙西—晋中 1000kV 交流联络 | 断面估算 | 7500 | 7500 | 5100 | 2380 | 蒙西至晋中交流工程，原晋北名称更正。未将变压器容量直接换算为有功限额。 基准沿用原模型。 | [S31](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201808/t20180803_630038.html) |
| 21 | 扎鲁特—青州 ±800kV 特高压直流 | 公开容量 | 8800 | 10000 | 7600 | 0 | 扎鲁特至青州输电能力。鲁固直流只计入本条。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S32](http://zfxxgk.nea.gov.cn/2020-09/07/c_139419855.htm) [S33](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310371904.htm) |
| 22 | 呼伦贝尔—辽宁直流及联络断面 | 通道估算 | 6500 | 6500 | 4420 | 1360 | 2024 年报核对，伊穆直流 3000 MW，其余联络及反向能力未核实，保留整组估值。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S34](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178467.htm) [S35](https://www.mee.gov.cn/gkml/sthjbgw/qt/201007/t20100705_191704.htm) |
| 23 | 东北—华北 高岭背靠背/绥中联网通道 | 通道估算 | 4800 | 4800 | 3264 | 1700 | 2024 年报核对，高岭背靠背 3000 MW，缺少与绥中联网的联合限额。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S32](http://zfxxgk.nea.gov.cn/2020-09/07/c_139419855.htm) [S36](https://www.mee.gov.cn/gkml/sthjbgw/qt/201205/t20120529_230520.htm) |
| 24 | 晋北—江苏 ±800kV 雁淮直流 | 公开容量 | 7200 | 8000 | 6850 | 0 | 雁淮直流设计能力，历史曾送 6850 MW，不能将设计能力视作每小时限额。 正向常态 6080 MW，历史记录支持的调节上限 6850 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S27](http://zfxxgk.nea.gov.cn/2023-07/20/c_1310762234.htm) [S37](https://www.nea.gov.cn/2021-04/16/c_139885198.htm) |
| 25 | 晋东南—南阳 1000kV 交流断面 | 断面估算 | 5500 | 5500 | 3740 | 2040 | 按晋东南至南阳一段计入豫晋交换，南阳至荆门另计。 基准沿用原模型。 | [S38](http://zfxxgk.nea.gov.cn/2020-09/11/c_139419788.htm) [S39](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202009/t20200907_797090.html) |
| 26 | 山西—河北南网 1000kV/500kV 外送通道 | 断面估算 | 11000 | 11000 | 7480 | 2720 | 晋电外送含多方向，不能将山西全省外送能力归给河北南网。 基准沿用原模型。 | [S38](http://zfxxgk.nea.gov.cn/2020-09/11/c_139419788.htm) |
| 27 | 山西—冀北/京津 500kV 通道 | 断面估算 | 6500 | 6500 | 4420 | 2040 | 大同至房山等进京路径归并，华北环网断面切换时限额待核。 基准沿用原模型。 | [S40](https://www.mee.gov.cn/ywgz/hjyxpj/jsxmhjyxpj/nscxmgs/201605/t20160522_339281.shtml) [S41](http://zfxxgk.nea.gov.cn/2021-08/10/c_1310376613.htm) |
| 28 | 金上—湖北 ±800kV 特高压直流 | 公开容量 | 7200 | 8000 | 6080 | 0 | 金上送湖北双极额定容量。卡麦和帮果共用受端，现有模型合并送端，不能解释为全部来自四川。 | [S42](https://www.nea.gov.cn/20251222/8e7f9557093443a9b695b6f1e0e8340a/c.html) [S43](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202212/t20221202_1006752.html) |
| 29 | 锦屏/白鹤滩—江苏 ±800kV 特高压直流群 | 工程合计 | 14200 | 15200 | 11552 | 0 | 2024 年可靠性年报列锦苏 7200 MW、建苏 8000 MW。两项额定容量合计，未核实同时送出限额。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S44](https://www.nea.gov.cn/2016-08/12/c_135589239.htm) [S17](http://zfxxgk.nea.gov.cn/2021-07/15/c_1310375755.htm) [S45](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202011/t20201106_806878.html) [S46](https://www.nea.gov.cn/2024-11/29/c_1310787382.htm) [S47](http://www.gov.cn/xinwen/2022-12/30/content_5734232.htm) [S98](https://www.nea.gov.cn/2015-08/11/c_134504784.htm) [S99](http://zfxxgk.nea.gov.cn/2021-07/30/c_1310375758.htm) |
| 30 | 溪洛渡/白鹤滩—浙江 ±800kV 特高压直流群 | 工程合计 | 14200 | 16000 | 12160 | 0 | 宾金、白浙两条工程各 8000 MW，按铭牌求和，未核实同时可用能力。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S17](http://zfxxgk.nea.gov.cn/2021-07/15/c_1310375755.htm) [S46](https://www.nea.gov.cn/2024-11/29/c_1310787382.htm) [S99](http://zfxxgk.nea.gov.cn/2021-07/30/c_1310375758.htm) |
| 31 | 向家坝—上海 ±800kV 复奉特高压直流 | 公开容量 | 6000 | 6400 | 4864 | 0 | 2024 年可靠性年报列复奉直流额定输送容量 6400 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S44](https://www.nea.gov.cn/2016-08/12/c_135589239.htm) [S48](https://www.nea.gov.cn/2019-10/11/c_138464003.htm) [S98](https://www.nea.gov.cn/2015-08/11/c_134504784.htm) |
| 32 | 雅中—江西 ±800kV 特高压直流 | 公开容量 | 7200 | 8000 | 6080 | 0 | 2024 年可靠性年报列雅湖直流额定输送容量 8000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S106](https://www.huaihua.gov.cn/huaihua/c101116/202101/2f5a4229349649aaa344bd8b2909a80f.shtml) [S49](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201907/t20190711_709149.html) [S50](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687216.htm) [S46](https://www.nea.gov.cn/2024-11/29/c_1310787382.htm) [S99](http://zfxxgk.nea.gov.cn/2021-07/30/c_1310375758.htm) [S17](http://zfxxgk.nea.gov.cn/2021-07/15/c_1310375755.htm) |
| 33 | 德阳—宝鸡 ±500kV 直流（川陕互济） | 公开容量 | 2800 | 3000 | 2040 | 1904 | 川陕互济工程公开容量，反向沿用原方向假设，不以互济总量作双向同时可送量。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S51](http://zfxxgk.nea.gov.cn/2021-07/13/c_1310375906.htm) |
| 34 | 葛洲坝、林枫等至上海等值直流群 | 通道估算 | 6000 | 6000 | 4560 | 0 | 2024 年报核对，葛南 1164 MW、林枫和宜华各 3000 MW。沪端等值组的纳入范围和同时受电能力待核。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S52](https://www.nea.gov.cn/2011-07/30/c_131085635.htm) [S53](https://www.nea.gov.cn/2016-03/11/c_135179585.htm) |
| 35 | 龙泉—政平 ±500kV 直流 | 公开容量 | 3000 | 3000 | 2280 | 0 | 2024 年可靠性年报列龙政直流额定输送容量 3000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S53](https://www.nea.gov.cn/2016-03/11/c_135179585.htm) |
| 36 | 三峡—广东 ±500kV 江城直流 | 公开容量 | 2800 | 3000 | 2280 | 0 | 2024 年可靠性年报列江城直流额定输送容量 3000 MW。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S54](https://www.nea.gov.cn/2010-04/23/c_131081130.htm) [S55](http://zfxxgk.nea.gov.cn/2024-07/31/c_1310784366.htm) |
| 37 | 云南—广东 特高压直流群（楚穗/普侨/新东/昆柳龙等） | 通道估算 | 29500 | 29500 | 22420 | 0 | 2024 年报核对，楚穗、普侨、新东各 5000 MW。昆柳龙广东端计 5000 MW，其他工程及合组限额待核。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S56](http://www.sasac.gov.cn/n2588025/n2588124/c15259262/content.html) [S57](https://www.ndrc.gov.cn/xwdt/tzgg/202012/t20201231_1261310.html) [S58](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201807/t20180704_630023.html) [S59](https://www.nea.gov.cn/2014-03/11/c_133176052.htm) [S60](https://www.nea.gov.cn/2020-07/31/c_139254469.htm) |
| 38 | 云南—广西 昆柳龙/鲁西交直流通道 | 通道估算 | 5500 | 5500 | 3740 | 1700 | 2024 年报核对，鲁西背靠背 3000 MW，昆柳龙广西端计 3000 MW。合组限额待核，反向不含昆柳龙。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S56](http://www.sasac.gov.cn/n2588025/n2588124/c15259262/content.html) [S57](https://www.ndrc.gov.cn/xwdt/tzgg/202012/t20201231_1261310.html) [S58](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201807/t20180704_630023.html) |
| 39 | 贵州—广东 ±500kV 高肇/兴安及交流西电东送通道 | 通道估算 | 12500 | 12500 | 9500 | 0 | 2024 年报核对，兴安直流 3000 MW，高肇及交流合并限额待核。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S61](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178500.htm) [S62](https://www.nea.gov.cn/2020-09/23/c_139389667.htm) |
| 40 | 贵州—广西 500kV 联络断面 | 断面估算 | 3800 | 3800 | 2584 | 1700 | 黔桂省际交流联络，南网西电东送总量不能拆作单一省对限额。 基准沿用原模型。 | [S63](https://www.nea.gov.cn/2018-01/02/c_136866779.htm) |
| 41 | 广西—广东 500kV 东送断面 | 断面估算 | 9500 | 9500 | 6460 | 2720 | 仅归并桂粤交流东送，昆柳龙直送广东不重复计入。 基准沿用原模型。 | [S63](https://www.nea.gov.cn/2018-01/02/c_136866779.htm) |
| 42 | 广东—海南 500kV 海底电缆联网通道 | 断面估算 | 1200 | 1200 | 816 | 408 | 按两回跨海联网等值处理，停运一回时应使用分时限额。 基准沿用原模型。 | [S64](https://www.nea.gov.cn/2019-03/08/c_137877874.htm) |
| 43 | 新疆—甘肃 750kV 交流联络 | 断面估算 | 6800 | 6800 | 4624 | 3060 | 新疆与西北主网交流外送分阶段提升，缺分配至甘肃的最新双向限额。 基准沿用原模型。 | [S65](https://www.nea.gov.cn/20251017/9cbbbb0566b24a5eadc2040bf47b96c7/c.html) [S66](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202604/t20260407_1148339.html) |
| 44 | 青海—甘肃 750kV 省间交流断面 | 断面估算 | 7200 | 7200 | 4896 | 3740 | 郭隆至武胜第三回为青甘联络的一部分，多回线同时交换按估值。 基准沿用原模型。 | [S67](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202106/t20210624_841540.html) [S68](https://www.nea.gov.cn/2022-08/12/c_1310687270.htm) |
| 45 | 甘肃—宁夏 750kV 省间交流断面 | 断面估算 | 5500 | 5500 | 3740 | 3740 | 宁夏接入西北主网有记录，不能从宁夏全网外送能力拆得甘宁限额。 基准沿用原模型。 | [S18](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375771.htm) |
| 46 | 甘肃—陕西 750kV 省间交流断面 | 断面估算 | 6500 | 6500 | 4420 | 3400 | 参考兰州东至平凉至乾县工程，按甘陕等值边处理，缺同口径断面限额，沿用历史双向估值。 基准沿用原模型。 | [S69](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178521.htm) |
| 47 | 宁夏—陕西 750kV 省间交流断面 | 断面估算 | 5500 | 5500 | 3740 | 3060 | 宁陕双向互济按等值估计，不含单列的宁东直流。 基准沿用原模型。 | [S18](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375771.htm) |
| 48 | 西藏—四川 500kV 川藏联网通道 | 断面估算 | 650 | 650 | 442 | 748 | 川藏联网双向交换，金上直送湖北通道单列。 基准沿用原模型。 | [S70](https://www.nea.gov.cn/2014-03/19/c_133196858.htm) [S71](https://www.nea.gov.cn/20250805/a15597154d2942ab856b162f48a40dc1/c.html) |
| 49 | 西藏—青海 ±400kV 青藏直流（丰水外送/枯水受电） | 断面估算 | 550 | 550 | 374 | 680 | 2024 年报列柴拉直流 600 MW，扩建后双向运行限额待核，保留丰枯期方向估值。 | [S100](https://prpq.nea.gov.cn/ndbg/13475.html) [S72](https://www.nea.gov.cn/2018-06/01/c_137222446.htm) [S73](http://zfxxgk.nea.gov.cn/2024-06/11/c_1310784368.htm) |
| 50 | 四川—重庆 1000kV/500kV 特高压交流环网 | 断面估算 | 11500 | 11500 | 7820 | 3400 | 川渝交流网架已有扩建，早期约 6000 MW 不能覆盖后续工程。 基准沿用原模型。 | [S74](https://www.gov.cn/yaowen/tupian/202501/content_6997518.htm) [S75](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202301/t20230113_1012732.html) [S76](http://zfxxgk.nea.gov.cn/2020-09/07/c_139420073.htm) |
| 51 | 重庆—湖北 500kV 渝鄂背靠背柔直通道 | 公开容量 | 4500 | 5000 | 3400 | 3060 | 渝鄂背靠背总输送容量，双向互斥。反向可送比例仍待核。 | [S77](https://www.nea.gov.cn/2018-10/12/c_137528097.htm) |
| 52 | 冀北—北京 500kV/张北柔直进京通道 | 断面估算 | 12500 | 12500 | 8500 | 2720 | 张北柔直额定输电能力 4500 MW，另含冀北进京交流网，禁止把换流站容量相加。 基准沿用原模型。 | [S78](https://www.nea.gov.cn/2021-05/08/c_139932554.htm) [S79](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201708/t20170831_420705.htm) |
| 53 | 天津—北京 500kV/1000kV 进京联络断面 | 断面估算 | 6500 | 6500 | 4420 | 3060 | 京津唐网内交换的等值边，未查到津京单独双向可用容量。 基准沿用原模型。 | [S80](https://www.nea.gov.cn/2017-06/22/c_136383707.htm) |
| 54 | 河北南网—北京 1000kV/500kV 进京通道 | 断面估算 | 8000 | 8000 | 5440 | 2720 | 河北南网进京为模型等值路径，雄安受电能力不直接用于反推。 基准沿用原模型。 | [S81](http://zfxxgk.nea.gov.cn/2021-07/10/c_1310376586.htm) |
| 55 | 冀北—天津 500kV 通道 | 断面估算 | 7500 | 7500 | 5100 | 2720 | 冀北至天津交流联络与蒙西送天津南路径可能共用网架，按等值估计。 基准沿用原模型。 | [S29](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201411/t20141103_291053.htm) |
| 56 | 冀北—河北南网 1000kV/500kV 省内联络 | 断面估算 | 6500 | 6500 | 4420 | 3400 | 张北至雄安线路有记录，冀北与河北南网全部交换限额仍需核实。 基准沿用原模型。 | [S81](http://zfxxgk.nea.gov.cn/2021-07/10/c_1310376586.htm) |
| 57 | 河北南网—山东 1000kV 特高压交流双环网 | 断面估算 | 10500 | 10500 | 7140 | 6460 | 参考华北入鲁交流网架，未查到冀南至山东独立限额。 基准沿用原模型。 | [S26](https://www.nea.gov.cn/2018-04/28/c_137143325.htm) |
| 58 | 天津—山东 1000kV 特高压交流通道 | 断面估算 | 6500 | 6500 | 4420 | 4420 | 锡盟至山东交流工程只作网架参考，天津南至山东段单独等值。 基准沿用原模型。 | [S82](https://www.nea.gov.cn/2014-07/09/c_133471109.htm) [S26](https://www.nea.gov.cn/2018-04/28/c_137143325.htm) |
| 59 | 黑龙江—吉林 500kV 断面 | 断面估算 | 7500 | 7500 | 5100 | 2720 | 林海至平安等省间联络。黑龙江全省外送能力还含蒙东方向，不能全部归给吉林。 基准沿用原模型。 | [S83](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202610/t20261026_1184648.html) [S84](http://zfxxgk.nea.gov.cn/2021-08/04/c_1310376597.htm) |
| 60 | 吉林—辽宁 500kV 断面 | 断面估算 | 7000 | 7000 | 4760 | 3060 | 吉辽省间第四回工程可核，吉辽交流断面，缺少同口径的逐向限额，按负荷侧在辽宁的历史方向估值。 基准沿用原模型。 | [S85](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178476.htm) |
| 61 | 蒙东—吉林 500kV 联络断面 | 断面估算 | 4000 | 4000 | 2720 | 2040 | 蒙东与吉林汇集电力存在共享路径，不能用鲁固直流容量替代。 基准沿用原模型。 | [S86](http://zfxxgk.nea.gov.cn/2021-07/21/c_1310376589.htm) |
| 62 | 安徽—江苏(苏南) 1000kV/500kV 皖电东送通道 | 断面估算 | 13000 | 13000 | 8840 | 6120 | 皖电东送多条交流路径，淮南至南京段按省界等值。 基准沿用原模型。 | [S87](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201702/t20170228_397926.htm) [S88](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178579.htm) |
| 63 | 安徽—浙江 1000kV 特高压交流通道 | 断面估算 | 11000 | 11000 | 7480 | 5440 | 皖南至浙北段单独计入，不能把整条皖电东送工程再计一次。 基准沿用原模型。 | [S88](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178579.htm) |
| 64 | 江苏(苏南)—上海 1000kV/500kV 通道 | 断面估算 | 15000 | 15000 | 10200 | 4080 | 淮南至南京至上海通道的苏沪段及其他联络线合并。 基准沿用原模型。 | [S87](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201702/t20170228_397926.htm) |
| 65 | 浙江—上海 1000kV/500kV 通道 | 断面估算 | 9500 | 9500 | 6460 | 4760 | 浙北至上海为交流环网组成部分，独立限额待核。 基准沿用原模型。 | [S88](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178579.htm) |
| 66 | 江苏(苏南)—浙江 1000kV/500kV 通道 | 断面估算 | 10500 | 10500 | 7140 | 6460 | 参考华东环网资料，苏浙联络为等值边，双向能力受华东环网约束，缺乏独立限额。 基准沿用原模型。 | [S89](http://zfxxgk.nea.gov.cn/2021-08/04/c_1310486072.htm) [S90](https://www.nea.gov.cn/2018-02/09/c_136962288.htm) |
| 67 | 福建—浙江 1000kV 榕浙特高压交流通道 | 参考估算 | 8000 | 6800 | 4624 | 4080 | 采用浙福工程早期近期输电能力估值。远期规划 10500 MW 以上未作为已投运上限。 | [S91](https://www.nea.gov.cn/2014-03/28/c_133219877.htm) [S92](https://www.mee.gov.cn/gkml/sthjbgw/qt/201212/t20121231_244477.htm) |
| 68 | 福建—广东 闽粤联网背靠背直流 | 公开容量 | 2000 | 2000 | 2000 | 1360 | 闽粤背靠背两个 1000 MW 单元，双向互斥。 正向常态 1360 MW，历史记录支持的调节上限 2000 MW。 | [S93](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202104/t20210423_830098.html) [S94](https://www.gov.cn/lianbo/difang/202405/content_6950535.htm) |
| 69 | 河南—湖北 1000kV/500kV 联络断面 | 断面估算 | 8500 | 8500 | 5780 | 5780 | 南阳至荆门段，四省受电能力增量不可作为独立豫鄂限额。 基准沿用原模型。 | [S39](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202009/t20200907_797090.html) [S95](https://www.nea.gov.cn/2024-11/08/c_1310787164.htm) |
| 70 | 湖北—湖南 1000kV/500kV 联络断面 | 断面估算 | 9500 | 9500 | 6460 | 5100 | 荆门至长沙段及其他交流联络，不能以华中环网增容替代。 基准沿用原模型。 | [S39](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202009/t20200907_797090.html) [S95](https://www.nea.gov.cn/2024-11/08/c_1310787164.htm) |
| 71 | 湖北—江西 1000kV/500kV 联络断面 | 断面估算 | 8000 | 8000 | 5440 | 4420 | 武汉至南昌工程可核，鄂赣同时送受限额待核。 基准沿用原模型。 | [S96](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202208/t20220805_991063.html) [S95](https://www.nea.gov.cn/2024-11/08/c_1310787164.htm) |
| 72 | 长沙—南昌 1000kV 交流联络 | 断面估算 | 6500 | 6500 | 4420 | 4420 | 按湘赣环网段等值，华中四省受电增量未拆分计入。 基准沿用原模型。 | [S95](https://www.nea.gov.cn/2024-11/08/c_1310787164.htm) [S50](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687216.htm) |

## 2024 年直流系统核对

[国家能源局和中电联年报](https://prpq.nea.gov.cn/ndbg/13475.html)中的总输送电量按亿千瓦时除以 10 转成 TWh。两项工程按系统相加，双向工程不把总量折作净送出。页码按 PDF 文件顺序。

| 通道 | 年报系统 | 额定容量 MW | 总输送电量 TWh | 原文页码 |
|---|---|---:|---:|---|
| 昌吉—古泉 ±1100kV 特高压直流 | 吉泉 | 12000 | 68.373 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 哈密南—郑州 ±800kV 特高压直流 | 天中 | 8000 | 45.409 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 酒泉—湖南 ±800kV 祁韶特高压直流 | 祁韶 | 8000 | 35.404 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 青海—河南 ±800kV 绿电特高压直流 | 青豫 | 8000 | 19.036 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 宁东—山东 ±660kV 直流 | 银东 | 4000 | 22.530 | [123](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=123) |
| 灵州—绍兴 ±800kV 特高压直流 | 灵绍 | 8000 | 55.713 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 陕北—湖北 ±800kV 特高压直流 | 陕武 | 8000 | 33.589 | [128](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=128) |
| 上海庙—山东 ±800kV 特高压直流 | 昭沂 | 10000 | 44.825 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 锡盟—泰州 ±800kV 特高压直流 | 锡泰 | 10000 | 44.212 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 扎鲁特—青州 ±800kV 特高压直流 | 鲁固 | 10000 | 44.528 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 晋北—江苏 ±800kV 雁淮直流 | 雁淮 | 8000 | 54.386 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 锦屏/白鹤滩—江苏 ±800kV 特高压直流群 | 锦苏、建苏 | 15200 | 59.617 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) [128](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=128) |
| 溪洛渡/白鹤滩—浙江 ±800kV 特高压直流群 | 宾金、金塘 | 16000 | 53.232 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) [128](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=128) |
| 向家坝—上海 ±800kV 复奉特高压直流 | 复奉 | 6400 | 26.378 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 雅中—江西 ±800kV 特高压直流 | 雅湖 | 8000 | 17.763 | [127](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=127) |
| 德阳—宝鸡 ±500kV 直流（川陕互济） | 德宝 | 3000 | 15.695 | [123](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=123) |
| 龙泉—政平 ±500kV 直流 | 龙政 | 3000 | 12.195 | [123](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=123) |
| 三峡—广东 ±500kV 江城直流 | 江城 | 3000 | 14.585 | [123](https://prpq.nea.gov.cn/uploads/file1/20250331/67ea4fb889529.pdf#page=123) |

## 输送电量交叉核查

以整段外送电量除以自然小时数，检查默认限额能否容纳历史平均外送。该均值不能代替小时限额或预测误差。

| 通道 | 统计区间 | 外送电量 TWh | 平均功率 MW | 默认正向限额 MW | 资料 |
|---|---|---:|---:|---:|---|
| 昌吉—古泉 ±1100kV 特高压直流 | 2026-01-01 至 2026-09-30 | 53.89 | 8225 | 9120 | [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 哈密南—郑州 ±800kV 特高压直流 | 2026-01-01 至 2026-09-30 | 35.33 | 5392 | 6080 | [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 哈密—重庆 ±800kV 特高压直流 | 2026-01-01 至 2026-09-30 | 27.67 | 4223 | 6080 | [S97](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| 陇东—山东 ±800kV 特高压直流（2025投运） | 2025-05-08 至 2026-01-20 | 20.21 | 3264 | 8000 | [S13](https://www.nea.gov.cn/20260206/db982c437f3d40ed9ab274fe9b18a389/c.html) |

## 公开资料索引

| 编号 | 发布日期 | 发布站点 | 文件或报道 |
|---|---|---|---|
| S01 | 2009-08-11 | www.mee.gov.cn | [关于750千伏乌鲁木齐北~吐鲁番~哈密输变电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_179457.htm) |
| S02 | 2019-12-31 | www.nea.gov.cn | [甘肃酒泉弃风弃光率大幅下降 将打造多能互补示范基地](https://www.nea.gov.cn/2019-12/31/c_138669357.htm) |
| S03 | 2021-08-09 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第6501号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375769.htm) |
| S04 | 2018-08-30 | www.nea.gov.cn | [特高压“入地”穿越长江 输电通道首次采用GIL技术](https://www.nea.gov.cn/2018-08/30/c_137430627.htm) |
| S05 | 2020-09-22 | zfxxgk.nea.gov.cn | [对十三届全国人大三次会议第2677号建议的答复复文摘要](http://zfxxgk.nea.gov.cn/2020-09/22/c_139573229.htm) |
| S06 | 2021-08-02 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第8065号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/02/c_1310375759.htm) |
| S07 | 2020-09-07 | zfxxgk.nea.gov.cn | [对十三届全国人大三次会议第2601号建议的答复](http://zfxxgk.nea.gov.cn/2020-09/07/c_139420066.htm) |
| S08 | 2022-06-28 | zfxxgk.nea.gov.cn | [对十三届全国人大五次会议第0367号建议的答复 国能建电力〔2022〕26号](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687222.htm) |
| S09 | 2025-06-13 | www.nea.gov.cn | [国家电网：哈密-重庆±800千伏特高压 直流输电工程投产送电](https://www.nea.gov.cn/20250615/feb7d39fcfb446d698031ac7b41023e9/c.html) |
| S10 | 2023-10-16 | www.mee.gov.cn | [关于哈密～重庆±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202310/t20231017_1043318.html) |
| S11 | 2021-08-10 | zfxxgk.nea.gov.cn | [关于政协第十三届全国委员会第四次会议第1472号（工交邮电类227号）提案答复的函](http://zfxxgk.nea.gov.cn/2021-08/10/c_1310376616.htm) |
| S12 | 2020-04-29 | www.nea.gov.cn | [湖南能源监管办积极应对弃电严峻形势 督促落实国家可再生能源消纳政策](https://www.nea.gov.cn/2020-04/29/c_139017274.htm) |
| S13 | 2026-02-06 | www.nea.gov.cn | [甘肃能源监管办有效监管推动 “陇电入鲁”工程实现“满功率”运行](https://www.nea.gov.cn/20260206/db982c437f3d40ed9ab274fe9b18a389/c.html) |
| S14 | 2021-08-09 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第4310号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375770.htm) |
| S15 | 2014-04-18 | www.nea.gov.cn | [检修外电入鲁“大动脉” 确保电网迎峰度夏](https://www.nea.gov.cn/2014-04/18/c_133271847.htm) |
| S16 | 2019-07-11 | www.nea.gov.cn | [外电入鲁最大输送电力首次突破2000万千瓦](https://www.nea.gov.cn/2019-07/11/c_138218117.htm) |
| S17 | 2021-07-15 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第1790号建议的答复复文摘要](http://zfxxgk.nea.gov.cn/2021-07/15/c_1310375755.htm) |
| S18 | 2021-08-09 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第6834号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310375771.htm) |
| S19 | 2025-08-20 | www.gov.cn | [宁夏—湖南±800千伏特高压直流输电工程投产送电](https://www.gov.cn/yaowen/tupian/202508/content_7037276.htm) |
| S20 | 2023-10-18 | www.mee.gov.cn | [关于宁夏～湖南±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202310/t20231018_1043469.html) |
| S21 | 2021-07-13 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第3490号建议的答复](http://zfxxgk.nea.gov.cn/2021-07/13/c_1310375910.htm) |
| S22 | 2024-03-15 | www.gov.cn | [陕北—安徽特高压工程、岳西抽蓄电站开工](https://www.gov.cn/lianbo/difang/202403/content_6939593.htm) |
| S23 | 2024-06-12 | www.mee.gov.cn | [关于陕北～安徽±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202406/t20240624_1078790.html) |
| S24 | 2026-01-09 | www.nea.gov.cn | [元旦期间国家电网12万人坚守岗位电亮万家](https://www.nea.gov.cn/20260109/4146a7fda38444b0be9635f0d96aeb8f/c.html) |
| S25 | 2015-06-11 | www.mee.gov.cn | [关于上海庙～山东±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201506/t20150616_303745.htm) |
| S26 | 2018-04-28 | www.nea.gov.cn | [山东累计接纳省外来电4千亿千瓦时 减少煤炭消费近2亿吨](https://www.nea.gov.cn/2018-04/28/c_137143325.htm) |
| S27 | 2023-07-20 | zfxxgk.nea.gov.cn | [对十四届全国人大一次会议第7322号建议的答复 国能建电力〔2023〕73号](http://zfxxgk.nea.gov.cn/2023-07/20/c_1310762234.htm) |
| S28 | 2015-06-16 | www.mee.gov.cn | [关于锡盟～江苏泰州±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201506/t20150618_304023.htm) |
| S29 | 2014-10-31 | www.mee.gov.cn | [关于蒙西～天津南1000千伏交流输变电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201411/t20141103_291053.htm) |
| S30 | 2022-07-13 | www.nea.gov.cn | [华北能源监管局召开能源电力保供专题会议](https://www.nea.gov.cn/2022-07/13/c_1310640952.htm) |
| S31 | 2018-07-31 | www.mee.gov.cn | [关于蒙西～晋中特高压交流工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201808/t20180803_630038.html) |
| S32 | 2020-09-07 | zfxxgk.nea.gov.cn | [对十三届全国人大三次会议第3512号建议的答复](http://zfxxgk.nea.gov.cn/2020-09/07/c_139419855.htm) |
| S33 | 2021-08-09 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第1109号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/09/c_1310371904.htm) |
| S34 | 2006-08-21 | www.mee.gov.cn | [关于呼伦贝尔～辽宁直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178467.htm) |
| S35 | 2010-06-25 | www.mee.gov.cn | [关于呼伦贝尔—辽宁直流输电工程环境影响补充报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/201007/t20100705_191704.htm) |
| S36 | 2012-05-23 | www.mee.gov.cn | [关于东北华北联网高岭背靠背换流站扩建工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/201205/t20120529_230520.htm) |
| S37 | 2021-04-16 | www.nea.gov.cn | [“晋电送苏”：跨省合作新样板](https://www.nea.gov.cn/2021-04/16/c_139885198.htm) |
| S38 | 2020-09-11 | zfxxgk.nea.gov.cn | [对十三届全国人大三次会议第7619号建议的答复](http://zfxxgk.nea.gov.cn/2020-09/11/c_139419788.htm) |
| S39 | 2020-09-04 | www.mee.gov.cn | [关于南阳～荆门～长沙1000千伏特高压交流输变电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202009/t20200907_797090.html) |
| S40 | 2007-12-11 | www.mee.gov.cn | [二○○七年十一月份拟批准的建设项目环境影响报告书(表)](https://www.mee.gov.cn/ywgz/hjyxpj/jsxmhjyxpj/nscxmgs/201605/t20160522_339281.shtml) |
| S41 | 2021-08-10 | zfxxgk.nea.gov.cn | [关于政协第十三届全国委员会第四次会议第1102号（工交邮电类128号）提案答复的函](http://zfxxgk.nea.gov.cn/2021-08/10/c_1310376613.htm) |
| S42 | 2025-12-22 | www.nea.gov.cn | [国家电网：金上—湖北±800千伏特高压 直流输电工程建成投运](https://www.nea.gov.cn/20251222/8e7f9557093443a9b695b6f1e0e8340a/c.html) |
| S43 | 2022-11-29 | www.mee.gov.cn | [关于金上～湖北±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202212/t20221202_1006752.html) |
| S44 | 2016-08-12 | www.nea.gov.cn | [四川能源监管办赴宜宾督查G20保电和汛期电力安全生产工作](https://www.nea.gov.cn/2016-08/12/c_135589239.htm) |
| S45 | 2020-11-02 | www.mee.gov.cn | [关于白鹤滩－江苏±800千伏特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202011/t20201106_806878.html) |
| S46 | 2024-11-29 | www.nea.gov.cn | [白鹤滩至浙江特高压输电工程完成首次年度检修](https://www.nea.gov.cn/2024-11/29/c_1310787382.htm) |
| S47 | 2022-12-30 | www.gov.cn | [白鹤滩“西电东送”大动脉全部竣工投产](http://www.gov.cn/xinwen/2022-12/30/content_5734232.htm) |
| S48 | 2019-10-11 | www.nea.gov.cn | [两大世界级电网创新工程投运](https://www.nea.gov.cn/2019-10/11/c_138464003.htm) |
| S49 | 2019-07-08 | www.mee.gov.cn | [关于雅中～江西±800kV特高压直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201907/t20190711_709149.html) |
| S50 | 2022-06-28 | zfxxgk.nea.gov.cn | [对十三届全国人大五次会议第2221号建议的答复 国能建电力〔2022〕21号](http://zfxxgk.nea.gov.cn/2022-06/28/c_1310687216.htm) |
| S51 | 2021-07-13 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第3265号建议的答复](http://zfxxgk.nea.gov.cn/2021-07/13/c_1310375906.htm) |
| S52 | 2011-07-30 | www.nea.gov.cn | [葛洲坝，中国二十世纪的水电丰碑——写在“万里长江第一坝”运行30周年之际](https://www.nea.gov.cn/2011-07/30/c_131085635.htm) |
| S53 | 2016-03-11 | www.nea.gov.cn | [华东能源监管局与三峡集团公司交流有关工作](https://www.nea.gov.cn/2016-03/11/c_135179585.htm) |
| S54 | 2010-04-23 | www.nea.gov.cn | [国家能源局发布一季度能源经济形势及二季度展望](https://www.nea.gov.cn/2010-04/23/c_131081130.htm) |
| S55 | 2024-07-31 | zfxxgk.nea.gov.cn | [对十四届全国人大二次会议第BH0170号建议的答复](http://zfxxgk.nea.gov.cn/2024-07/31/c_1310784366.htm) |
| S56 | 2020-07-31 | www.sasac.gov.cn | [南方电网提前投产世界首个±800千伏特高压多端柔性直流工程](http://www.sasac.gov.cn/n2588025/n2588124/c15259262/content.html) |
| S57 | 2020-12-31 | www.ndrc.gov.cn | [关于核定昆柳龙直流工程及配套交流工程临时输电价格的通知](https://www.ndrc.gov.cn/xwdt/tzgg/202012/t20201231_1261310.html) |
| S58 | 2018-06-28 | www.mee.gov.cn | [关于乌东德电站送电广东广西（昆柳龙直流）输电工程（特高压多端直流示范工程）环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/201807/t20180704_630023.html) |
| S59 | 2014-03-11 | www.nea.gov.cn | [广东新增500万千瓦清洁电能 年减排二氧化碳653万吨](https://www.nea.gov.cn/2014-03/11/c_133176052.htm) |
| S60 | 2020-07-31 | www.nea.gov.cn | [2019年重点专项监管报告](https://www.nea.gov.cn/2020-07/31/c_139254469.htm) |
| S61 | 2006-10-19 | www.mee.gov.cn | [关于贵州至广东第二回±500千伏直流输电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178500.htm) |
| S62 | 2020-09-23 | www.nea.gov.cn | [2020年二季度事故分析报告](https://www.nea.gov.cn/2020-09/23/c_139389667.htm) |
| S63 | 2018-01-02 | www.nea.gov.cn | [南方电网西电东送年度电量首破2000亿千瓦时](https://www.nea.gov.cn/2018-01/02/c_136866779.htm) |
| S64 | 2019-03-08 | www.nea.gov.cn | [海南联网二回工程海底电缆完成敷设 预计4月建成投运](https://www.nea.gov.cn/2019-03/08/c_137877874.htm) |
| S65 | 2025-10-17 | www.nea.gov.cn | [新疆能源监管办认真履行监管职责 推动“疆电外送”第三条交流通道如期开工](https://www.nea.gov.cn/20251017/9cbbbb0566b24a5eadc2040bf47b96c7/c.html) |
| S66 | 2026-04-07 | www.mee.gov.cn | [关于哈密~敦煌第三回750千伏线路工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202604/t20260407_1148339.html) |
| S67 | 2021-06-22 | www.mee.gov.cn | [关于青海郭隆至甘肃武胜第三回750千伏线路工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202106/t20210624_841540.html) |
| S68 | 2022-08-12 | www.nea.gov.cn | [关于政协十三届全国委员会第五次会议第00453号（工交邮电类051号）提案答复的函 国能提电力〔2022〕67号](https://www.nea.gov.cn/2022-08/12/c_1310687270.htm) |
| S69 | 2006-11-08 | www.mee.gov.cn | [关于西北电网有限公司750千伏拉西瓦～官亭、拉西瓦～西宁输变电工程、750千伏兰州东～平凉～乾县输变电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178521.htm) |
| S70 | 2014-03-19 | www.nea.gov.cn | [川藏联网工程开工建设 西藏再添“电力天路”](https://www.nea.gov.cn/2014-03/19/c_133196858.htm) |
| S71 | 2025-06-30 | www.nea.gov.cn | [关于政协第十四届全国委员会第三次会议第03303号（工交邮电类496号）提案答复的函](https://www.nea.gov.cn/20250805/a15597154d2942ab856b162f48a40dc1/c.html) |
| S72 | 2018-06-01 | www.nea.gov.cn | [“电力天路”向西藏输电超52亿千瓦时](https://www.nea.gov.cn/2018-06/01/c_137222446.htm) |
| S73 | 2024-06-11 | zfxxgk.nea.gov.cn | [关于政协十四届全国委员会第一次会议第02440号（经济发展类170号）提案答复的函](http://zfxxgk.nea.gov.cn/2024-06/11/c_1310784368.htm) |
| S74 | 2025-01-09 | www.gov.cn | [川渝特高压交流工程为成渝 “双城记”增添新动能](https://www.gov.cn/yaowen/tupian/202501/content_6997518.htm) |
| S75 | 2023-01-10 | www.mee.gov.cn | [关于川渝特高压交流工程（甘孜～天府南～成都东、天府南～铜梁1000千伏交流工程）环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202301/t20230113_1012732.html) |
| S76 | 2020-09-07 | zfxxgk.nea.gov.cn | [对十三届全国人大三次会议第7292号建议的答复](http://zfxxgk.nea.gov.cn/2020-09/07/c_139420073.htm) |
| S77 | 2018-10-12 | www.nea.gov.cn | [华中能源监管局高度关注渝鄂直流背靠背工程相关情况](https://www.nea.gov.cn/2018-10/12/c_137528097.htm) |
| S78 | 2021-05-08 | www.nea.gov.cn | [北京冬奥会将实现100%清洁能源供电](https://www.nea.gov.cn/2021-05/08/c_139932554.htm) |
| S79 | 2017-08-28 | www.mee.gov.cn | [关于张北可再生能源柔性直流电网示范工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201708/t20170831_420705.htm) |
| S80 | 2017-06-22 | www.nea.gov.cn | [华北能源监管局组织召开华北电网2017年迎峰度夏暨厂网联席会议](https://www.nea.gov.cn/2017-06/22/c_136383707.htm) |
| S81 | 2021-07-10 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第9064号建议的答复](http://zfxxgk.nea.gov.cn/2021-07/10/c_1310376586.htm) |
| S82 | 2014-07-09 | www.nea.gov.cn | [山东发改委：“外电入鲁”后电价不会上涨](https://www.nea.gov.cn/2014-07/09/c_133471109.htm) |
| S83 | 2026-10-26 | www.mee.gov.cn | [关于林海~平安第二回500千伏交流线路工程生态环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202610/t20261026_1184648.html) |
| S84 | 2021-08-04 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第10101号建议的答复](http://zfxxgk.nea.gov.cn/2021-08/04/c_1310376597.htm) |
| S85 | 2006-09-07 | www.mee.gov.cn | [关于东北电网有限公司吉辽省间第四回500千伏输变电工程、500千伏霍林河~通辽~沙岭输变电工程和500千伏本溪徐家变电所二期工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178476.htm) |
| S86 | 2021-07-21 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第9740号建议的答复](http://zfxxgk.nea.gov.cn/2021-07/21/c_1310376589.htm) |
| S87 | 2017-02-23 | www.mee.gov.cn | [关于淮南～南京～上海1000千伏交流输变电工程变动环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/spwj1/201702/t20170228_397926.htm) |
| S88 | 2006-12-20 | www.mee.gov.cn | [关于皖电东送淮南~上海输变电工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/200910/t20091023_178579.htm) |
| S89 | 2021-08-04 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第2118号建议的答复 复文摘要](http://zfxxgk.nea.gov.cn/2021-08/04/c_1310486072.htm) |
| S90 | 2018-02-09 | www.nea.gov.cn | [水下78米，世界最大特高压GIL管廊越过水压峰值](https://www.nea.gov.cn/2018-02/09/c_136962288.htm) |
| S91 | 2014-03-28 | www.nea.gov.cn | [浙北—福州特高压交流输变电工程加紧建设](https://www.nea.gov.cn/2014-03/28/c_133219877.htm) |
| S92 | 2012-12-31 | www.mee.gov.cn | [关于浙北～福州特高压交流工程环境影响报告书的批复](https://www.mee.gov.cn/gkml/sthjbgw/qt/201212/t20121231_244477.htm) |
| S93 | 2021-04-22 | www.mee.gov.cn | [关于闽粤联网工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202104/t20210423_830098.html) |
| S94 | 2024-05-11 | www.gov.cn | [闽粤联网工程首次“满负荷”向广东送电](https://www.gov.cn/lianbo/difang/202405/content_6950535.htm) |
| S95 | 2024-11-08 | www.nea.gov.cn | [华中特高压交流环网建成](https://www.nea.gov.cn/2024-11/08/c_1310787164.htm) |
| S96 | 2022-08-04 | www.mee.gov.cn | [关于武汉～南昌1000千伏特高压交流输变电工程环境影响报告书的批复](https://www.mee.gov.cn/xxgk2018/xxgk/xxgk11/202208/t20220805_991063.html) |
| S97 | 2026-10-30 | www.nea.gov.cn | [前三季度新疆外送电量超1300亿千瓦时](https://www.nea.gov.cn/20261030/27016975d9ce4ca4917f4a95f1390458/c.html) |
| S98 | 2015-08-11 | www.nea.gov.cn | [2015年7月全国电力安全生产情况](https://www.nea.gov.cn/2015-08/11/c_134504784.htm) |
| S99 | 2021-07-30 | zfxxgk.nea.gov.cn | [对十三届全国人大四次会议第7550号建议的答复](http://zfxxgk.nea.gov.cn/2021-07/30/c_1310375758.htm) |
| S100 | 2025-03-31 | prpq.nea.gov.cn | [2024年全国电力可靠性年度报告](https://prpq.nea.gov.cn/ndbg/13475.html) |
| S101 | 2025-09-12 | www.jiangsu.gov.cn | [盐城成为长三角首个新能源并网容量超2000万千瓦城市](https://www.jiangsu.gov.cn/art/2025/9/12/art_88959_11639580.html) |
| S102 | 2025-04-08 | www.csg.cn | [南方电网公司全力支撑经济大省挑大梁 保障“再造一个新广东”用能需求](https://www.csg.cn/xwzx/2025/2025gsyw/202504/t20250408_346656.html) |
| S103 | 2025-12-30 | www.impc.com.cn | [国家电网：蒙西—京津冀±800千伏特高压直流输电工程开工](https://www.impc.com.cn/content/2025-12/30/content_1144332.html) |
| S104 | 2025-01-11 | www.impc.com.cn | [用心守护灯火璀璨 奉献谱写光明赞歌](https://www.impc.com.cn/content/2025-01/11/content_1096678.html) |
| S105 | 2021-03-31 | www.ndrc.gov.cn | [陕北-湖北±800千伏特高压直流输电线路工程（湖北段）全线贯通](https://www.ndrc.gov.cn/fggz/zcssfz/dffz/202103/t20210331_1271372.html) |
| S106 | 2021-01-18 | www.huaihua.gov.cn | [西电东送：雅中至江西800千伏特高压直流输电工程加紧施工](https://www.huaihua.gov.cn/huaihua/c101116/202101/2f5a4229349649aaa344bd8b2909a80f.shtml) |
| S107 | 2025-08-08 | xbj.nea.gov.cn | [灵绍直流工程累计外送电量超4000亿千瓦时](https://xbj.nea.gov.cn/dtyw/hyxx/202508/t20250808_285496.html) |
| S108 | 2026-06-30 | www.ah.gov.cn | [“陕电入皖”投运](https://www.ah.gov.cn/zwyw/jryw/565525591.html) |
| S109 | 2025-08-19 | xbj.nea.gov.cn | [“宁电入湘”工程累计送电量突破30亿千瓦时](https://xbj.nea.gov.cn/dtyw/hyxx/202508/t20250819_285927.html) |
| S110 | 2026-06-03 | jsb.nea.gov.cn | [江苏能源监管办关于持续做好电力市场信息披露工作的通知](https://jsb.nea.gov.cn/dtyw/tz/202606/t20260603_302444.html) |
