import type {
  ChatMessage,
  KnowledgeAsset,
  Order,
  Product,
  RagHit,
  StoryboardShot,
  VideoTask,
} from '@/types'

/** 内联 SVG 占位图，无需外部网络资源 */
const thumb = (label: string, from = '#6d7cff', to = '#a58bff') =>
  `data:image/svg+xml;utf8,${encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" width="120" height="90"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="${from}"/><stop offset="1" stop-color="${to}"/></linearGradient></defs><rect width="120" height="90" fill="url(#g)"/><text x="60" y="52" text-anchor="middle" font-size="20" fill="#fff" font-family="sans-serif">${label}</text></svg>`,
  )}`

export const mockProducts: Product[] = [
  { id: 'P0001', title: '【露营季】JEEP 正品防掉杯盖运动水杯 一键弹扣', image: thumb('水杯'), platform: '拼多多', price: 35.7, cost: 15.2, stock: 145933, sales: 159005, status: '在售', source: 'API 采集' },
  { id: 'P0002', title: '【三利】毛巾10A抗菌洗脸家用纯棉不掉毛', image: thumb('毛巾', '#ff9a76', '#ff6b8b'), platform: '拼多多', price: 6.9, cost: 3.1, stock: 0, sales: 122000, status: '在售', source: 'API 采集' },
  { id: 'P0003', title: '2026 新款女士高腰显瘦阔腿裤 垂感休闲裤', image: thumb('女裤', '#4ecdc4', '#44a08d'), platform: '1688', price: 39.9, cost: 22.0, stock: 860, sales: 42310, status: '在售', source: '表格导入' },
  { id: 'P0004', title: '便携折叠蓝牙键盘 无线静音办公平板适用', image: thumb('键盘', '#f7b733', '#fc4a1a'), platform: '1688', price: 89.0, cost: 52.0, stock: 35, sales: 8900, status: '在售', source: '表格导入' },
  { id: 'P0005', title: '家用香薰加湿器 静音大容量 卧室办公室', image: thumb('加湿器', '#8e2de2', '#4a00e0'), platform: '拼多多', price: 59.9, cost: 28.5, stock: 12, sales: 21050, status: '下架', source: '手动录入' },
]

export const mockAssets: KnowledgeAsset[] = [
  {
    id: 'K001',
    title: '月销 10 万的保温杯文案是怎么写的',
    platform: '小红书',
    format: '图文笔记',
    industry: '家居日用',
    score: 88,
    content: '开头只用了 3 句话：①通勤怕水凉 ②骑行单手难开盖 ③保温杯洗不干净。中间穿插参数但不念参数，实测 12 小时仍保温 65℃，最后一句「35 块买不锈钢内胆还要什么自行车」直接收口。',
    tags: ['保温杯', '痛点开场', '价格锚点', '实测数据'],
    status: '已索引',
    indexedAt: '2026-12-07 14:20',
  },
  {
    id: 'K002',
    title: '35 元的 JEEP 水杯：骑行户外露营场景',
    platform: '抖音',
    format: '短视频脚本',
    industry: '家居日用',
    score: 79,
    content: '别划走，这杯子我后悔没早买。夏天怕水变温，冬天单手拧不开吗？JEEP 正品防掉，狂甩不松，一键弹扣，轻装登山轻松入包，只要 35 块 7。',
    tags: ['水杯', '场景化', '口播', '转化'],
    status: '已索引',
    indexedAt: '2026-12-07 15:02',
  },
  {
    id: 'K003',
    title: '小红书爆款毛巾笔记：宿舍好物合集',
    platform: '小红书',
    format: '图文笔记',
    industry: '家居日用',
    score: 72,
    content: '封面用手洗前后对比图，标题「宿舍滴水不干的毛巾真的存在吗」。正文按材质—吸水实验—晾晒速度三段走，评论区置顶补链接。',
    tags: ['毛巾', '对比图', '实验测评'],
    status: '已索引',
    indexedAt: '2026-12-08 09:41',
  },
  {
    id: 'K004',
    title: '公众号长图文：为什么好杯子贵一点',
    platform: '微信公众号',
    format: '长图文',
    industry: '家居日用',
    score: 65,
    content: '先讲 304 与 316 内胆差别，再用一张对比表说明保温实测数据，最后落到「买错了要换三次」的成本账，结尾引导进橱窗。',
    tags: ['长图文', '科普', '成本账'],
    status: '索引中',
    indexedAt: '2026-12-09 11:15',
  },
  {
    id: 'K005',
    title: '知乎回答：通勤水杯选购避坑指南',
    platform: '知乎',
    format: '长图文',
    industry: '家居日用',
    score: 70,
    content: '先给结论再展开：看内胆材质、看杯盖结构、看清洗难度。每一点配一张实拍图，最后说明 30 元档位的合理预期。',
    tags: ['知乎', '避坑', '结构解析'],
    status: '已索引',
    indexedAt: '2026-12-09 16:30',
  },
]

export const mockRagHits: RagHit[] = [
  { assetId: 'K001', title: '月销 10 万的保温杯文案是怎么写的', excerpt: '开头只用了 3 句话：通勤怕水凉、骑行单手难开盖、保温杯洗不干净……', score: 0.86, vectorScore: 0.86, platform: '小红书' },
  { assetId: 'K002', title: '35 元的 JEEP 水杯：骑行户外露营场景', excerpt: '夏天怕水变温，冬天单手拧不开吗？一键弹扣，轻装登山轻松入包……', score: 0.78, vectorScore: 0.78, platform: '抖音' },
  { assetId: 'K005', title: '知乎回答：通勤水杯选购避坑指南', excerpt: '看内胆材质、看杯盖结构、看清洗难度，30 元档位的合理预期……', score: 0.63, vectorScore: 0.63, platform: '知乎' },
]

export const mockShots: StoryboardShot[] = [
  { id: 'S01', seq: 1, start: 0, duration: 3.5, visual: '商品正面特写，缓慢推进，背景虚化', image: thumb('水杯', '#6d7cff', '#a58bff'), narration: '别划走，这杯子我后悔没早买。', caption: '后悔没早买的杯子', transition: '淡入淡出', camera: '特写' },
  { id: 'S02', seq: 2, start: 3.5, duration: 4.0, visual: '通勤场景插画：地铁扶手 + 保温杯，镜头横移', image: thumb('通勤', '#4facfe', '#00f2fe'), narration: '夏天怕水变温，冬天单手拧不开吗？', caption: '通勤怕水凉 · 单手拧不开', transition: '推入', camera: '中景' },
  { id: 'S03', seq: 3, start: 7.5, duration: 4.5, visual: '杯盖弹扣结构特写，手指按下弹扣，慢动作', image: thumb('弹扣', '#fa709a', '#fee140'), narration: 'JEEP 正品防掉，狂甩不松，一键弹扣。', caption: '一键弹扣 · 狂甩不松', transition: '缩放', camera: '特写' },
  { id: 'S04', seq: 4, start: 12, duration: 3.5, visual: '登山背包侧袋插入水杯，全景转俯拍', image: thumb('登山', '#43e97b', '#38f9d7'), narration: '轻装登山，轻松入包。', caption: '轻装出行', transition: '淡入淡出', camera: '全景' },
  { id: 'S05', seq: 5, start: 15.5, duration: 3.0, visual: '商品主图居中，价格标签弹出，定格收口', image: thumb('35元', '#f6d365', '#fda085'), narration: '只要 35 块 7。', caption: '¥35.7 到手', transition: '无', camera: '特写' },
]

export const mockVideoTasks: VideoTask[] = [
  { id: 'V001', productTitle: 'JEEP 运动水杯 · 抖音口播', cover: thumb('水杯'), status: '已完成', progress: 100, duration: 18.5, createdAt: '2026-12-10 16:22' },
  { id: 'V002', productTitle: '抗菌毛巾 · 小红书图文动效', cover: thumb('毛巾', '#ff9a76', '#ff6b8b'), status: '分镜就绪', progress: 60, duration: 15.0, createdAt: '2026-12-11 09:10' },
  { id: 'V003', productTitle: '阔腿裤 · 商品海报', cover: thumb('女裤', '#4ecdc4', '#44a08d'), status: '草稿', progress: 10, duration: 0, createdAt: '2026-12-11 11:45' },
]

export const mockChat: ChatMessage[] = [
  { id: 'M1', role: 'user', content: '这个水杯保温多久？', time: '13:04' },
  { id: 'M2', role: 'ai', content: '您好，JEEP 不锈钢保温杯采用 304 内胆，实测 12 小时仍可保温约 65℃，日常通勤与户外使用完全足够，链接在这里：[商品链接]', time: '13:04', sentiment: '正向' },
  { id: 'M3', role: 'user', content: '地址填错了能改吗', time: '13:06' },
  { id: 'M4', role: 'ai', content: '可以为您申请修改收货地址，请提供订单号与新地址，我帮您提交修改申请。', time: '13:06', sentiment: '中性' },
  { id: 'M5', role: 'user', content: '太差了，三天还没发货，骗人的吧', time: '13:08' },
  { id: 'M6', role: 'ai', content: '非常抱歉给您带来不好的体验。您的订单目前处于已付款待发货状态，我已为您加急催单并申请了 5 元补偿券，请问这样可以吗？', time: '13:08', sentiment: '负向' },
]

export const mockOrders: Order[] = [
  { id: 'DD20261210001', customer: 'y***n', product: 'JEEP 运动水杯', amount: 35.7, status: '已发货', logistics: 'SF1234567890 · 运输中', createdAt: '2026-12-10 12:03' },
  { id: 'DD20261210002', customer: 'g***5', product: '三利抗菌毛巾', amount: 6.9, status: '退款中', logistics: '已签收 · 申请退货', createdAt: '2026-12-10 18:26' },
  { id: 'DD20261211003', customer: 'l***8', product: '高腰阔腿裤', amount: 39.9, status: '已付款', logistics: '待发货', createdAt: '2026-12-11 09:41' },
  { id: 'DD20261211004', customer: 'w***2', product: '折叠蓝牙键盘', amount: 89.0, status: '已完成', logistics: '已签收', createdAt: '2026-12-11 10:15' },
]

export const mockDashboard = {
  orders: 2841,
  sales: 196420.5,
  members: 7632,
  platforms: [
    { name: '拼多多', value: 58 },
    { name: '小红书', value: 22 },
    { name: '抖音', value: 12 },
    { name: '1688', value: 8 },
  ],
  sentiment: { positive: 78, neutral: 24, negative: 24 },
  forecast: [
    { day: '周一', actual: 320, forecast: 340 },
    { day: '周二', actual: 410, forecast: 395 },
    { day: '周三', actual: 380, forecast: 420 },
    { day: '周四', actual: 460, forecast: 445 },
    { day: '周五', actual: 520, forecast: 480 },
    { day: '周六', actual: 0, forecast: 560 },
    { day: '周日', actual: 0, forecast: 510 },
  ],
}

export const mockAlerts = [
  { id: 'A1', product: '折叠蓝牙键盘', stock: 35, safety: 100, suggest: 200, level: '紧急' as const },
  { id: 'A2', product: '家用香薰加湿器', stock: 12, safety: 80, suggest: 150, level: '紧急' as const },
  { id: 'A3', product: '高腰阔腿裤', stock: 860, safety: 500, suggest: 0, level: '充足' as const },
]
