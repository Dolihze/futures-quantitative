# 样式目录

本目录包含缘码期货量化交易系统的所有页面样式文件。

## 目录结构

```
styles/
├── index.css          # 样式入口文件（可选，用于全局导入）
├── Trading.css        # 交易页面样式
├── Home.css           # 首页样式
├── Backtest.css       # 回测页面样式（策略总览 index.vue 与策略详情 Detail.vue 共用）
├── Login.css          # 登录页面样式
├── Review.css         # 交易复盘页面样式（index.vue 和它的子组件共用的部分：布局、空状态、加载中等）
├── ReviewKline.css    # 复盘页「当天交易回放」组件（ReviewKline.vue）自己的样式
├── DepthMarket.css    # 深度行情页面样式（views/DepthMarket/index.vue）
├── DepthMarketPopper.css  # 深度行情页「设置」弹出层样式（非 scoped，teleport 到 body）
├── DepthKline.css     # 深度行情「K 线图」组件（DepthKline.vue）自己的样式
├── DepthBook.css      # 深度行情「五档盘口」组件（DepthBook.vue）自己的样式
├── DepthFootprint.css # 深度行情「足迹图」组件（DepthFootprint.vue）自己的样式
├── Database.css       # 数据库管理页面样式（views/Database/index.vue，BackupPanel.vue 也复用其公共部分）
├── DatabasePopper.css # 数据库管理页导入弹窗 / 品种下拉样式（非 scoped）
├── Backup.css         # 数据库管理页「数据备份与迁移」标签（BackupPanel.vue）自己的样式
├── BackupPopper.css   # 「数据备份与迁移」导入弹窗样式（非 scoped）
├── RecordHistoryDialog.css  # 量化监控页「历史跟单记录」弹窗（RecordHistoryDialog.vue）样式
└── README.md          # 本说明文档
```

> 约定：`.vue` 文件里的 `<style>` 块只写 `@import`，不直接写样式规则；所有规则都放在本目录的 CSS 文件中。

## 样式隔离说明

每个页面的样式都实现了**作用域隔离**，通过以下方式确保样式不会相互影响：

1. **Vue Scoped CSS**: 在 Vue 组件中使用 `<style scoped>`，确保样式只作用于当前组件
2. **独立文件**: 每个页面的样式都存储在独立的 CSS 文件中
3. **类名语义化**: 使用语义化的类名，避免全局样式冲突

## 使用方法

### 在 Vue 组件中引入样式

每个 Vue 组件已经通过以下方式引入了对应的样式文件：

```vue
<style scoped>
@import '@/styles/页面名称.css';
</style>
```

例如：
- `views/Trading/index.vue` → `@import '@/styles/Trading.css';`
- `views/Home/index.vue` → `@import '@/styles/Home.css';`
- `views/Backtest/index.vue`、`views/Backtest/Detail.vue` → `@import '@/styles/Backtest.css';`
- `views/Login/index.vue` → `@import '@/styles/Login.css';`
- `views/Review/index.vue`、`views/Review/ReviewFunding.vue` → `@import '@/styles/Review.css';`
- `views/DepthMarket/index.vue` → `@import '@/styles/DepthMarket.css';`
- `views/Database/index.vue` → `@import '@/styles/Database.css';`
- `views/Database/BackupPanel.vue` → 先 `@import '@/styles/Database.css';`（公共部分），再 `@import '@/styles/Backup.css';`；非 scoped 块引入 `BackupPopper.css`
- `views/DepthMarket/DepthKline.vue` / `DepthBook.vue` / `DepthFootprint.vue` → 各自对应的 `DepthKline.css` / `DepthBook.css` / `DepthFootprint.css`
- `views/DepthMarket/index.vue` 的非 scoped 块 → `@import '@/styles/DepthMarketPopper.css';`
- `views/Monitor/RecordHistoryDialog.vue` → `@import '@/styles/RecordHistoryDialog.css';`
- `views/Review/ReviewKline.vue` → 先 `@import '@/styles/Review.css';`（共用部分），再 `@import '@/styles/ReviewKline.css';`（自己的样式，顺序不能反）

### 添加新页面样式

如果需要添加新页面的样式，请遵循以下步骤：

1. 在本目录下创建新的 CSS 文件，如 `NewPage.css`
2. 在对应的 Vue 组件中引入该样式文件
3. 更新本文档的目录结构说明

### 修改现有样式

1. 找到对应页面的 CSS 文件
2. 直接在 CSS 文件中修改样式
3. 保存后，Vite 开发服务器会自动热更新

## 样式规范

### 命名规范

- 使用 **kebab-case**（短横线分隔）命名类名
- 类名应具有语义化，反映元素的功能或内容
- 避免使用过于简短或含义不明的类名

示例：
```css
/* ✅ 推荐 */
.trading-container { }
.nav-left { }
.user-avatar { }

/* ❌ 不推荐 */
.tc { }
.nl { }
.div1 { }
```

### 选择器规范

- 优先使用类选择器，避免使用 ID 选择器
- 避免使用过于复杂的选择器链（层级不超过 3 层）
- 使用 `:deep()` 伪类覆盖 Element Plus 组件样式

示例：
```css
/* ✅ 推荐 */
.input-wrapper { }
.input-wrapper:focus-within { }
:deep(.el-button--primary) { }

/* ❌ 不推荐 */
#app > div > .container > .wrapper > input { }
```

### 颜色规范

系统采用深色主题，主要颜色包括：

- **背景色**: `#0f172a`（深蓝黑）、`#1a1a2e`（深紫黑）
- **卡片色**: `rgba(30, 41, 59, 0.6)`（半透明深灰）
- **边框色**: `rgba(71, 85, 105, 0.3)`（半透明灰）
- **主色调**: `#3b82f6`（蓝色）、`#00d4ff`（青色）
- **盈利色**: `#ef4444`（红色）
- **亏损色**: `#22c55e`（绿色）
- **文字色**: `#f1f5f9`（主文字）、`#94a3b8`（次要文字）

### 响应式设计

- 使用 `min-width`、`max-width` 等属性实现响应式布局
- 使用 CSS Grid 和 Flexbox 实现弹性布局
- 避免使用固定像素值，优先使用相对单位（rem、em、%）

## 样式覆盖说明

对于 Element Plus 组件的样式覆盖，使用 Vue 3 的 `:deep()` 伪类：

```css
:deep(.el-button--primary) {
  background: linear-gradient(135deg, #3b82f6 0%, #2563eb 100%);
  border: none;
}
```

这样可以确保样式能够穿透到子组件内部。

## 动画规范

- 动画时长：过渡动画 `0.2s`，复杂动画 `0.3s`
- 缓动函数：`ease`（默认）、`linear`（旋转动画）
- 避免同时触发大量动画，影响性能

## 维护指南

1. **定期清理**: 删除不再使用的样式规则
2. **注释说明**: 为复杂的样式规则添加注释
3. **分组管理**: 相关样式规则放在一起，使用注释分隔不同模块
4. **复用优先**: 发现重复样式时，考虑提取为公共样式

## 注意事项

⚠️ **重要提示**：
- 不要删除 Vue 组件中的 `<style scoped>` 标签
- 修改样式后，确保验证页面显示效果
- 新增样式时，考虑与现有样式的兼容性
- 避免在 CSS 中使用 `!important`，除非确实需要覆盖内联样式

---

**最后更新**: 2026-10-18  
**维护者**: 开发团队
