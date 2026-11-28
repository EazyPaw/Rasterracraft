# Profile Patch

选择 Minecraft 正版玩家档案，使用其玩家名、UUID 与皮肤，并自动显示服务器中其他玩家的独立皮肤。

## 使用

1. 主菜单 → 模组 → 启用 Profile Patch → 配置。
2. 输入正版玩家名，点击“查询 / 刷新”或按 Enter。
3. 查询成功后显示规范玩家名、完整 UUID，以及叠加帽子外层的头像；外层尺寸为内层的 9/8。
4. 点击“保存并返回”。下次加入单人世界或多人服务器时使用保存的玩家名。取消或 Esc 不保存。

服务器同步过来的其他玩家名会自动用于查询其正版档案，下载完成前显示默认皮肤。每个玩家独立使用自己的贴图，包括背包中的玩家模型；支持 64×64、64×32 旧皮肤、Steve 和 Alex 纤细手臂、帽子和衣服外层。小窗口可滚轮查看信息。

## 查询与缓存

- UUID：`GET https://api.minecraftservices.com/minecraft/profile/lookup/name/<username>`。
- 皮肤属性：`GET https://sessionserver.mojang.com/session/minecraft/profile/<uuid>?unsigned=false`。
- 解码 `textures` 的 Base64 JSON，检查档案 UUID，再从 `textures.minecraft.net` 通过 HTTPS 获取 PNG；保留原始属性及签名。本模组不执行签名的密码学验证。
- 查询在后台线程执行，连接有超时；输入错误、玩家不存在、限流、网络错误会显示提示。输入更改后不会应用过期查询结果。
- `data/mods/profile_patch/settings.json` 保存选中档案；`cache/` 按玩家缓存皮肤，24 小时刷新，网络不可用时可继续使用缓存。自动查询失败后至少等待 60 秒重试；手动刷新直接重新查询。
- `skin.png` 已不再用作全局皮肤替换；本模组不会更改原版资源。

## 服务端

客户端与服务端均可独立安装。服务端启用后会根据握手玩家名自行查询正版 UUID，用于服务器玩家身份、同步及存档；结果保存到 `identities.json`。客户端发送的 UUID 不作为服务端依据。没有服务端模组的服务器仍按游戏原有规则分配离线 UUID，但玩家名与客户端显示的皮肤仍有效。要让其他人看到皮肤，对方客户端也需要启用本模组。

查询公开档案不验证账号所有权，也不是 Microsoft 登录。首次查询失败且没有历史 UUID 缓存时，服务端使用原有离线 UUID；已缓存的正版 UUID 在网络故障时保持稳定。启用服务端模组会使正版玩家名对应的存档身份从离线 UUID 切换为正版 UUID，独立服务器已有背包数据应按需迁移；单人世界遵循游戏原有主玩家迁移逻辑。
