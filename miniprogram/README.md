# 云集优选小程序

原生微信小程序，对接 `server/` 下的 FastAPI 后端（默认 `http://127.0.0.1:3000`）。

## 启动方式

1. 先启动后端：

   ```bash
   cd server
   python -m app.run
   ```

2. 打开微信开发者工具 -> 导入项目 -> 目录选 `miniprogram/`。AppID 可用 `project.config.json` 里的测试配置，也可以换成自己的测试号。

3. 右上角 **详情 -> 本地设置**，勾选「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」，否则本地 `http://127.0.0.1:3000` 请求会被拦掉。

4. 真机预览时，把 `config.js` 里的 `BASE_URL` 改成电脑局域网 IP，并确保防火墙放行 `3000` 端口：

   ```js
   const BASE_URL = 'http://192.168.x.x:3000'
   ```

## 目录与页面

共 17 个页面，包含用户购物端与人工坐席端：

```text
miniprogram/
├── app.js / app.json / app.wxss     全局入口、tabBar、公共样式
├── config.js                        后端地址
├── project.config.json              开发者工具配置
├── utils/
│   ├── request.js                   统一请求封装
│   └── agent.js                     坐席端相关封装
└── pages/
    ├── role/                        角色入口（用户 / 人工坐席）
    ├── index/                       首页
    ├── category/                    分类
    ├── detail/                      商品详情
    ├── cart/                        购物袋
    ├── favorites/                   收藏
    ├── address/ / addressEdit/      收货地址列表与编辑
    ├── checkout/                    结算确认
    ├── pay/                         支付页
    ├── orders/ / orderDetail/       订单列表与详情
    ├── review/                      评价
    ├── chat/                        用户客服对话
    ├── mine/                        我的
    └── agent/ / agentChat/          坐席会话列表与人工回复
```

## 说明

- 真实微信支付需要商户号、APIv3 密钥和证书（在后端 `server/.env` 中配置 `WXPAY_*`）；未配置时不能完成真实扣款。
- `project.private.config.json` 包含本机开发者工具私有设置，已被 `.gitignore` 排除。
