<template>
  <div class="db-container">
    <!-- 顶部导航栏 -->
    <nav class="navbar">
      <div class="nav-left">
        <router-link to="/" class="back-btn">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="15 18 9 12 15 6"/>
          </svg>
          返回首页
        </router-link>
        <h1 class="nav-page-title">数据库管理</h1>
      </div>
      <div class="nav-right">
        <UserMenu />
      </div>
    </nav>

    <div class="db-body">
      <div class="db-tabs" role="tablist">
        <button type="button" role="tab" class="db-tab" :class="{ active: tab === 'trades' }"
                :aria-selected="tab === 'trades'" @click="tab = 'trades'">交易记录</button>
        <button type="button" role="tab" class="db-tab" :class="{ active: tab === 'market' }"
                :aria-selected="tab === 'market'" @click="tab = 'market'">历史行情</button>
        <button type="button" role="tab" class="db-tab" :class="{ active: tab === 'lhb' }"
                :aria-selected="tab === 'lhb'" @click="tab = 'lhb'">龙虎榜</button>
        <button type="button" role="tab" class="db-tab" :class="{ active: tab === 'backup' }"
                :aria-selected="tab === 'backup'" @click="tab = 'backup'">数据备份与迁移</button>
      </div>

      <!-- ============ 交易记录 ============ -->
      <div v-if="tab === 'trades'" class="db-content">
        <el-dialog v-model="reviewImportVisible" title="导入交易记录" width="480px" class="db-import-dialog"
                   @closed="resetReviewImport" append-to-body :close-on-click-modal="!reviewImporting" :close-on-press-escape="!reviewImporting">
          <!-- 第 1 步：选择文件（只加入待导入列表，不上传） -->
          <el-upload
            ref="reviewUploadRef"
            drag
            multiple
            :auto-upload="false"
            :show-file-list="false"
            accept=".xlsx,.xls,.csv"
            :disabled="reviewImporting"
            :on-change="handleReviewFileChange"
            class="db-upload review-db-upload"
          >
            <div class="db-upload-text">
              <div class="db-upload-main">拖拽交易记录到此处，或 <em>点击选择</em>（可一次选多个）</div>
              <div class="db-upload-tip">支持 .xlsx / .xls / .csv，单个 20MB 以内。选好文件后点「开始导入」。</div>
            </div>
          </el-upload>

          <!-- 待导入 / 导入中 / 已完成：每个文件一行，带进度条 -->
          <div v-if="reviewTasks.length" class="db-tasks">
            <div v-for="t in reviewTasksDesc" :key="t.id" class="db-task" :class="t.status">
              <div class="db-task-line">
                <span class="task-icon">{{ taskIcon(t.status) }}</span>
                <span class="task-name" :title="t.name">{{ t.name }}</span>
                <span class="task-size">{{ formatSize(t.size) }}</span>
                <span class="task-msg">{{ t.message }}</span>
                <a v-if="t.status === 'pending' && !reviewImporting" class="task-remove" title="移除" @click="removeReviewTask(t.id)">✕</a>
              </div>
              <el-progress v-if="t.status === 'running'" :percentage="t.percent" :stroke-width="6"
                           :show-text="false" :indeterminate="t.percent >= 100" :duration="2" class="task-progress" />
            </div>
          </div>

          <template #footer>
            <span v-if="reviewTasks.length" class="db-dialog-hint">{{ reviewSummary }}</span>
            <el-button :disabled="reviewImporting" @click="reviewImportVisible = false">{{ reviewDoneCount ? '关闭' : '取消' }}</el-button>
            <el-button v-if="reviewDoneCount" :disabled="reviewImporting" @click="clearReviewTasks">清空列表</el-button>
            <el-button type="primary" :loading="reviewImporting" :disabled="!reviewPendingCount" @click="startReviewImport">
              {{ reviewImporting ? '导入中...' : `开始导入${reviewPendingCount ? `（${reviewPendingCount}）` : ''}` }}
            </el-button>
          </template>
        </el-dialog>

        <div class="db-panel">
          <div class="db-panel-head">
            <span>已导入的交易记录（{{ reviewFiles.length }}）</span>
            <span class="db-total" v-if="reviewFiles.length">
              共 {{ reviewTradeTotal.toLocaleString() }} 手成交 · {{ formatSize(reviewSizeTotal) }}
            </span>
            <!-- 同上：不用 :loading（会禁用点击），导入中关掉弹窗后仍能点开继续看进度 -->
            <el-button size="small" type="primary" plain class="db-import-btn" @click="reviewImportVisible = true">
              <el-icon v-if="reviewRunning" class="is-loading db-import-btn-icon"><Loading /></el-icon>
              <span>{{ reviewRunning ? `导入中（${reviewRunning}）` : '导入交易记录' }}</span>
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :disabled="!selectedReviewNames.length || reviewDeleting"
              :loading="reviewDeleting"
              @click="removeSelectedReviewFiles"
            >批量删除{{ selectedReviewNames.length ? `（${selectedReviewNames.length}）` : '' }}</el-button>
          </div>

          <div v-if="!reviewFiles.length" class="db-empty">
            {{ reviewLoading ? '加载中...' : `还没有数据。点上方“导入交易记录”导入成交明细（Excel / CSV），解析入库后会显示在这里。` }}
          </div>

          <div v-else class="db-table">
            <div class="db-row db-row-head review-row">
              <span class="c-check">
                <el-checkbox
                  :model-value="reviewAllChecked"
                  :indeterminate="reviewIndeterminate"
                  :disabled="reviewDeleting"
                  @change="toggleAllReview"
                />
              </span>
              <span class="c-symbol">文件</span>
              <span class="c-days">交易日</span>
              <span class="c-products">品种</span>
              <span class="c-num">成交手数</span>
              <span class="c-num">入库时间</span>
              <span class="c-num">大小</span>
              <span class="c-op">操作</span>
            </div>
            <div
              v-for="f in pagedReviewFiles"
              :key="f.name"
              class="db-row db-row-item review-row"
              :class="{ selected: selectedReview.includes(f.name) }"
              @click="toggleReviewSelect(f.name)"
            >
              <span class="c-check" @click.stop>
                <el-checkbox
                  :model-value="selectedReview.includes(f.name)"
                  :disabled="reviewDeleting"
                  @change="toggleReviewSelect(f.name)"
                />
              </span>
              <span class="c-symbol"><b :title="f.name">📄 {{ f.name }}</b></span>
              <template v-if="!f.error">
                <span class="c-days">{{ dayRange(f.days) }}</span>
                <span class="c-products" :title="f.products.join('、')">{{ f.products.join('、') }}</span>
                <span class="c-num">{{ f.tradeCount.toLocaleString() }}</span>
              </template>
              <span v-else class="c-err" :title="f.error">⚠ {{ f.error }}</span>
              <span class="c-num" :title="f.importedAt ? '已解析入库' : '尚未入库'">{{ f.importedAt ? formatDateTime(f.importedAt) : '--' }}</span>
              <span class="c-num">{{ formatSize(f.size) }}</span>
              <span class="c-op">
                <router-link v-if="!f.error" :to="{ path: '/review', query: { file: f.name } }" class="op-link" @click.stop>查看</router-link>
                <a class="op-link danger" @click.stop="removeReviewFile(f.name)">删除</a>
              </span>
            </div>
          </div>
        </div>
        <div class="db-pager">
          <el-pagination
            v-model:current-page="reviewPage"
            v-model:page-size="reviewPageSize"
            :page-sizes="PAGE_SIZES"
            :total="reviewFiles.length"
            layout="total, prev, pager, next, sizes"
            background
            size="small"
          />
        </div>
      </div>

      <!-- ============ 历史行情 ============ -->
      <div v-else-if="tab === 'market'" class="db-content">
        <el-dialog v-model="marketImportVisible" title="导入历史行情" width="480px" class="db-import-dialog"
                   @closed="resetMarketImport" append-to-body :close-on-click-modal="!marketImporting" :close-on-press-escape="!marketImporting">
          <div class="db-import-head">
            <span class="db-import-title">
              导入方式
              <!-- 批量导入的压缩包结构 / 命名规则说明：悬浮问号查看 -->
              <el-tooltip v-if="importMode === 'bulk'" effect="dark" placement="top" :show-after="100" popper-class="db-bulk-tip-popper">
                <el-icon class="db-help-icon"><QuestionFilled /></el-icon>
                <template #content>
                  支持 .zip / .rar，可一次导入多个压缩包（内部结构需相同）。<br />
                  压缩包结构：<code>YYYYMM/YYYYMMDD/合约.zip</code>（如 <code>202611/20261102/fu2611.zip</code>）。<br />
                  挑出所选品种的所有合约，解压后读取文件内的交易日，改名为「合约名_YYYYMMDD」保存，规则与单个 CSV 导入一致。
                </template>
              </el-tooltip>
            </span>
            <el-select v-model="importMode" size="default" style="width: 150px" :disabled="marketImporting">
              <el-option value="bulk" label="批量导入" />
              <el-option value="single" label="单个导入" />
            </el-select>
          </div>

          <!-- ===== 批量导入：选品种 + 选压缩包 -> 开始导入 ===== -->
          <div v-if="importMode === 'bulk'" class="db-bulk">
            <div class="db-bulk-form">
              <span class="db-bulk-label">导入品种</span>
              <el-select v-model="imp.products" multiple collapse-tags collapse-tags-tooltip :max-collapse-tags="2"
                       filterable allow-create default-first-option clearable
                       placeholder="可多选，也可输入品种代码，如 fu" class="db-bulk-select" :disabled="imp.busy"
                       popper-class="db-product-popper">
              <!-- 已选标签自己渲染：手敲 fu 回车创建的临时选项和预设「燃料油（fu）」value 相同，
                   Element 的选项缓存按 value 取，会拿到临时选项的 label（fu），所以这里统一按 value 查全称 -->
              <template #label="{ value }">{{ productLabel(value) }}</template>
              <!-- 有最近记录：「最近使用」（最多 5 个，最新在最上）+「全部品种」；没有记录时直接平铺。
                   最近使用里的品种不在「全部品种」里重复出现：同一个 value 出现两次会让选中态 / 键盘导航错乱 -->
              <template v-if="recentProductOptions.length">
                <el-option-group label="最近使用">
                  <el-option v-for="p in recentProductOptions" :key="p.value" :value="p.value" :label="`${p.label}（${p.value}）`">
                    <!-- 点击由 el-option 处理，checkbox 只负责显示勾选状态 -->
                    <el-checkbox :model-value="imp.products.includes(p.value)" tabindex="-1" class="db-product-check">
                      {{ p.label }}（{{ p.value }}）
                    </el-checkbox>
                  </el-option>
                </el-option-group>
                <el-option-group label="全部品种">
                  <el-option v-for="p in otherProductOptions" :key="p.value" :value="p.value" :label="`${p.label}（${p.value}）`">
                    <el-checkbox :model-value="imp.products.includes(p.value)" tabindex="-1" class="db-product-check">
                      {{ p.label }}（{{ p.value }}）
                    </el-checkbox>
                  </el-option>
                </el-option-group>
              </template>
              <template v-else>
                <el-option v-for="p in FUTURES_PRODUCTS" :key="p.value" :value="p.value" :label="`${p.label}（${p.value}）`">
                  <el-checkbox :model-value="imp.products.includes(p.value)" tabindex="-1" class="db-product-check">
                    {{ p.label }}（{{ p.value }}）
                  </el-checkbox>
                </el-option>
              </template>
            </el-select>
            </div>
            <div class="db-bulk-opt">
              <el-checkbox v-model="imp.overwrite" :disabled="imp.busy">已存在的同名文件直接覆盖（默认跳过）</el-checkbox>
            </div>

            <!-- 第 1 步：选择压缩包（可多个，只记下文件，不上传） -->
            <el-upload
              ref="bulkUploadRef"
              drag
              multiple
              :auto-upload="false"
              :show-file-list="false"
              accept=".zip,.rar"
              :disabled="imp.busy"
              :on-change="handleBulkFileChange"
              class="db-upload db-bulk-upload"
            >
              <div class="db-upload-text">
                <template v-if="bulkFiles.length">
                  <div class="db-upload-main">
                    已选择 <b>{{ bulkFiles.length }}</b> 个压缩包（共 {{ formatSize(bulkTotalSize) }}），可继续拖拽 / 点击追加
                  </div>
                  <div class="db-upload-tip">{{ imp.busy ? '导入进行中，不能更换文件' : '同名文件会自动去重；点击右侧 ✕ 可移除' }}</div>
                </template>
                <template v-else>
                  <div class="db-upload-main">拖拽全量压缩包到此处，或 <em>点击选择</em>（可一次选多个）</div>
                  <div class="db-upload-tip">支持 .zip / .rar，多个压缩包的内部结构需相同。选好品种和压缩包后点「开始导入」。</div>
                </template>
              </div>
            </el-upload>
            <div v-if="bulkFiles.length" class="db-bulk-files">
              <div v-for="f in bulkFiles" :key="f.name + f.size" class="db-bulk-file">
                <span class="db-bulk-file-name" :title="f.name">{{ f.name }}</span>
                <span class="db-bulk-file-size">{{ formatSize(f.size) }}</span>
                <a v-if="!imp.busy" class="task-remove" title="移除" @click="removeBulkFile(f)">✕</a>
              </div>
            </div>

            <!-- 第 2 步：进度 / 结果 -->
            <div v-if="imp.busy || imp.result || imp.error" class="db-bulk-status">
              <template v-if="imp.busy">
                <el-progress :percentage="imp.percent" :stroke-width="14" :format="() => `${imp.percent}%`" />
                <div class="db-bulk-progress-text">{{ imp.stageText }}</div>
              </template>
              <template v-else-if="imp.result">
                <div class="db-bulk-summary">
                  「{{ imp.result.originalName }}」<template v-if="(imp.result.archives || []).length > 1">（{{ imp.result.archives.length }} 个压缩包）</template>· 品种
                  <b v-for="p in imp.result.products" :key="p" :class="{ bad: !imp.result.perProduct[p] }"
                     :title="imp.result.perProduct[p] ? '' : '压缩包里没有这个品种的数据'">{{ p }}（{{ imp.result.perProduct[p] || 0 }}）</b>：
                  命中 <b>{{ imp.result.matched }}</b> 份，
                  新增 <b class="ok">{{ imp.result.imported }}</b>，
                  覆盖 <b class="ok">{{ imp.result.overwritten }}</b>，
                  跳过 <b>{{ imp.result.skipped }}</b>，
                  失败 <b :class="{ bad: imp.result.failed }">{{ imp.result.failed }}</b>；
                  涉及 {{ imp.result.contracts.length }} 个合约
                  <template v-if="imp.result.contracts.length">（{{ imp.result.contracts.join('、') }}）</template>
                </div>
                <div v-for="a in badArchives" :key="a.name" class="db-bulk-fail">
                  <span :title="a.name">{{ a.name }}</span>
                  <span>{{ a.message }}</span>
                </div>
                <div v-for="(it, i) in bulkFails" :key="i" class="db-bulk-fail">
                  <span :title="it.label">{{ it.label }}</span>
                  <span>{{ it.message }}</span>
                </div>
              </template>
              <div v-else class="db-bulk-fail"><span>导入失败</span><span>{{ imp.error }}</span></div>
            </div>
          </div>

          <!-- ===== 单个导入：选 CSV -> 开始导入 ===== -->
          <div v-else class="db-single">
            <el-upload
              ref="uploadRef"
              drag
              multiple
              :auto-upload="false"
              :show-file-list="false"
              accept=".csv"
              :disabled="singleImporting"
              :on-change="handleFileChange"
              class="db-upload"
            >
              <div class="db-upload-text">
                <div class="db-upload-main">拖拽 tick CSV 到此处，或 <em>点击选择</em>（可一次选多个）</div>
                <div class="db-upload-tip">
                  支持 .csv（UTF-8 / GBK），单个 500MB 以内。必需列：时间、最新价；
                  建议带成交量、持仓量、买卖盘口，足迹图还需要 BS（成交性质）列。选好文件后点「开始导入」。
                </div>
              </div>
            </el-upload>

            <div v-if="tasks.length" class="db-tasks">
              <div v-for="t in tasks" :key="t.id" class="db-task" :class="t.status">
                <div class="db-task-line">
                  <span class="task-icon">{{ taskIcon(t.status) }}</span>
                  <span class="task-name" :title="t.name">{{ t.name }}</span>
                  <span class="task-size">{{ formatSize(t.size) }}</span>
                  <span class="task-msg">{{ t.message }}</span>
                  <a v-if="t.status === 'pending' && !singleImporting" class="task-remove" title="移除" @click="removeTask(t.id)">✕</a>
                </div>
                <el-progress v-if="t.status === 'running'" :percentage="t.percent" :stroke-width="6"
                             :show-text="false" :indeterminate="t.percent >= 100" :duration="2" class="task-progress" />
              </div>
            </div>
          </div>

          <template #footer>
            <span v-if="importMode === 'single' && tasks.length" class="db-dialog-hint">{{ singleSummary }}</span>
            <el-button :disabled="marketImporting" @click="marketImportVisible = false">{{ marketHasResult ? '关闭' : '取消' }}</el-button>
            <el-button v-if="importMode === 'single' && singleDoneCount" :disabled="singleImporting" @click="clearTasks">清空列表</el-button>
            <el-button v-if="importMode === 'bulk'" type="primary" :loading="imp.busy"
                       :disabled="!bulkFiles.length || !bulkProducts.length || imp.busy" @click="startBulkImport">
              {{ imp.busy ? '导入中...' : '开始导入' }}
            </el-button>
            <el-button v-else type="primary" :loading="singleImporting" :disabled="!singlePendingCount" @click="startSingleImport">
              {{ singleImporting ? '导入中...' : `开始导入${singlePendingCount ? `（${singlePendingCount}）` : ''}` }}
            </el-button>
          </template>
        </el-dialog>

      <!-- 历史数据迁移（以前版本导入的 CSV -> 行情库）：后台进行，期间列表陆续出现 -->
      <div v-if="migration.running" class="db-migrate">
        <div class="db-migrate-text">
          正在把以前导入的 CSV 迁移进行情库（{{ migration.done }} / {{ migration.total }}）。迁移期间可以导入新数据，
          但暂时不能打开或删除合约；完成后原 CSV 会被删除，之后打开合约不再需要解析 CSV。
        </div>
        <el-progress :percentage="migrationPercent" :stroke-width="12" :format="() => `${migrationPercent}%`" />
        <div class="db-migrate-cur" :title="migration.current">{{ migration.current }}</div>
      </div>

      <!-- 合约表 -->
      <div class="db-panel">
        <div class="db-panel-head">
          <span>已导入的品种（{{ productGroups.length }}）· 合约（{{ contracts.length }}）</span>
          <span class="db-total" v-if="contracts.length">
            共 {{ totalFiles }} 份数据 · {{ totalTicks.toLocaleString() }} 笔 tick · 占用 {{ formatSize(totalSize) }}
          </span>
          <!-- 不能用 :loading：Element 的 loading 会让按钮不可点，导入中关掉弹窗就再也打不开了。
               导入中仍可点击，重新打开的弹窗直接显示 store 里的最新进度 -->
          <el-button size="small" type="primary" plain class="db-import-btn" @click="marketImportVisible = true">
            <el-icon v-if="imp.busy" class="is-loading db-import-btn-icon"><Loading /></el-icon>
            <span>{{ imp.busy ? `导入中 ${imp.percent}%` : '导入历史行情' }}</span>
          </el-button>
        </div>
        <div v-if="contracts.length" class="db-ledger-tip">
          这里是行情库的台账：导入成功的数据以列式文件保存，原始 CSV 不再保留。展开合约可以看到已导入的每个交易日、导入时间和来源；
          导入前对照这里即可避免重复导入（重复导入默认会提示并跳过）。
        </div>

        <div v-if="!contracts.length" class="db-empty">
          {{ loading ? '加载中...' : '还没有数据。从上方导入 tick CSV 或全量压缩包后会出现在这里。' }}
        </div>

        <div v-else class="db-table">
          <div class="db-row db-row-head">
            <span class="c-symbol">品种 / 合约</span>
            <span class="c-num">数据</span>
            <span class="c-num">交易日</span>
            <span class="c-num">tick 数</span>
            <span class="c-range">时间范围</span>
            <span class="c-flag">BS</span>
            <span class="c-op">操作</span>
          </div>

          <template v-for="g in pagedProductGroups" :key="g.code">
            <!-- 一级：品种 -->
            <div class="db-row db-row-item db-row-product" :class="{ open: expandedProducts.includes(g.code) }" @click="toggleProduct(g.code)">
              <span class="c-symbol">
                <i class="arrow">{{ expandedProducts.includes(g.code) ? '▾' : '▸' }}</i>
                <b>{{ g.code }}</b>
                <small v-if="g.label">{{ g.label }}</small>
                <em class="product-count">{{ g.contracts.length }} 个合约</em>
              </span>
              <span class="c-num">{{ g.fileCount }}</span>
              <span class="c-num">{{ g.dayCount }}</span>
              <span class="c-num">{{ g.tickCount.toLocaleString() }}</span>
              <span class="c-range">{{ g.start.slice(0, 16) }} ~ {{ g.end.slice(0, 16) }}</span>
              <span class="c-flag" :class="g.hasBs ? 'yes' : 'no'" :title="g.hasBs ? '全部合约都有成交性质' : '部分合约没有 BS 列，不支持足迹图'">
                {{ g.hasBs ? '✓' : '—' }}
              </span>
              <span class="c-op">
                <a class="op-link danger" @click.stop="removeProduct(g)">删除</a>
              </span>
            </div>

            <!-- 二级：该品种名下的合约 -->
            <template v-if="expandedProducts.includes(g.code)">
              <template v-for="c in g.contracts" :key="c.symbol">
                <div class="db-row db-row-item db-row-contract" :class="{ open: expanded === c.symbol }" @click="toggle(c.symbol)">
                  <span class="c-symbol">
                    <i class="arrow">{{ expanded === c.symbol ? '▾' : '▸' }}</i>
                    <b>{{ c.symbol }}</b>
                    <small v-if="c.name">{{ c.name }}</small>
                  </span>
                  <span class="c-num">{{ c.fileCount }}</span>
                  <span class="c-num">{{ c.dayCount }}</span>
                  <span class="c-num">{{ c.tickCount.toLocaleString() }}</span>
                  <span class="c-range">{{ c.start.slice(0, 16) }} ~ {{ c.end.slice(0, 16) }}</span>
                  <span class="c-flag" :class="c.hasBs ? 'yes' : 'no'" :title="c.hasBs ? '有成交性质，支持足迹图' : '没有 BS 列，不支持足迹图'">
                    {{ c.hasBs ? '✓' : '—' }}
                  </span>
                  <span class="c-op">
                    <router-link :to="{ path: '/depth', query: { symbol: c.symbol } }" class="op-link" @click.stop>查看</router-link>
                    <a class="op-link danger" @click.stop="removeContract(c)">删除</a>
                  </span>
                </div>

                <!-- 三级：该合约名下的文件 -->
                <div v-if="expanded === c.symbol" class="db-files">
                  <div class="db-covered" :title="c.days.join('、')">
                    已导入交易日（{{ c.dayCount }} 天）：{{ dayCompact(c) }}
                  </div>
                  <div v-if="c.missingDays?.length" class="db-missing" :title="c.missingDays.join('、')">
                    缺失交易日（{{ c.missingDays.length }} 天，已排除周末和法定节假日）：{{ missingCompact(c) }}
                  </div>
                  <div v-for="f in c.files" :key="f.name" class="db-file">
                    <span class="f-name" :title="f.name">🗄 {{ f.name }}</span>
                    <span class="f-days">{{ dayRange(f.days) }}</span>
                    <span class="f-num">{{ f.tickCount.toLocaleString() }} 笔</span>
                    <span class="f-num">{{ formatSize(f.size) }}</span>
                    <span class="f-time" :title="f.source ? `来源：${f.source}` : ''">{{ f.importedAt ? formatMtime(f.importedAt) : '' }}</span>
                    <span class="f-src" :title="f.source">{{ f.source }}</span>
                    <a class="op-link danger" @click.stop="removeFile(f.name)">删除</a>
                  </div>
                </div>
              </template>
            </template>
          </template>
        </div>
      </div>
      <div class="db-pager">
        <el-pagination
          v-model:current-page="marketPage"
          v-model:page-size="marketPageSize"
          :page-sizes="PAGE_SIZES"
          :total="productGroups.length"
          layout="total, prev, pager, next, sizes"
          background
          size="small"
        />
      </div>

      <!-- 无法识别的文件 -->
      <div v-if="unrecognized.length" class="db-panel warn">
        <div class="db-panel-head"><span>⚠ 无法识别的文件（{{ unrecognized.length }}）· 未能迁移进行情库，仍保留在 {{ dir }} 文件夹</span></div>
        <div class="db-files flat">
          <div v-for="f in unrecognized" :key="f.name" class="db-file">
            <span class="f-name" :title="f.name">📄 {{ f.name }}</span>
            <span class="f-err">{{ f.error }}</span>
            <span class="f-num">{{ formatSize(f.size) }}</span>
            <a class="op-link danger" @click.stop="removeUnrecognized(f.name)">删除</a>
          </div>
        </div>
      </div>
      </div>

      <!-- ============ 龙虎榜：席位持仓排名 CSV 的导入与台账 ============ -->
      <LhbPanel v-else-if="tab === 'lhb'" />

      <!-- ============ 数据备份与迁移：整体导出 / 导入 ============ -->
      <BackupPanel v-else-if="tab === 'backup'" @imported="onBackupImported" />
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { ElMessageBox } from 'element-plus'
import { notify } from '@/utils/notify'
import { useRoute } from 'vue-router'
import {
  uploadDepthFile, getDepthContracts, deleteDepthContract, deleteDepthFile, deleteDepthUnrecognized,
  uploadReviewFile, getReviewFilesDetail, deleteReviewFile
} from '@/api'
import { FUTURES_PRODUCTS } from '@/constants/futuresProducts'
import { useDepthImportStore } from '@/stores/depthImport'
import BackupPanel from './BackupPanel.vue'
import LhbPanel from './LhbPanel.vue'
import { usePager, PAGE_SIZES } from '@/utils/usePager'

const route = useRoute()
// 当前 Tab：trades = 交易记录，market = 历史行情，lhb = 龙虎榜，backup = 数据备份与迁移（可用 ?tab=market / ?tab=lhb / ?tab=backup 直达）
const TABS = ['trades', 'market', 'lhb', 'backup']
const queryTab = String(route.query.tab || '')     // ?tab= 可能是数组或空，统一成字符串再比较
const tab = ref(TABS.includes(queryTab) ? queryTab : 'trades')
const uploadRef = ref(null)
const loading = ref(false)
const dir = ref('depth_files')
const contracts = ref([])
const unrecognized = ref([])
// 以前版本导入的 CSV 正在后台迁移进行情库时的进度（running=false 表示没有在迁移）
const migration = ref({ running: false, total: 0, done: 0, current: '', pending: 0 })
const migrationPercent = computed(() => (migration.value.total ? Math.min(100, Math.round((migration.value.done / migration.value.total) * 100)) : 0))
let migrationTimer = 0
const expanded = ref('')          // 展开的合约（显示它名下的文件）
const expandedProducts = ref([])  // 展开的品种（显示它名下的合约），可同时展开多个
const tasks = ref([])

const totalFiles = computed(() => contracts.value.reduce((s, c) => s + c.fileCount, 0))
const totalTicks = computed(() => contracts.value.reduce((s, c) => s + c.tickCount, 0))
const totalSize = computed(() => contracts.value.reduce((s, c) => s + c.size, 0))

// ---------- 按品种分组（一级：品种，二级：合约，三级：文件） ----------
const PRODUCT_NAMES = Object.fromEntries(FUTURES_PRODUCTS.map((p) => [p.value, p.label]))

// 合约代码 -> 品种代码（大写）：带交易所前缀（SHFE.fu2611）或后缀（A2607.XDCE）都取合约本体开头的字母
function productOf(symbol) {
  const s = String(symbol || '').trim()
  const parts = s.split('.')
  // 取含数字的那一段当合约本体（SHFE.fu2611 -> fu2611；A2607.XDCE -> A2607）；都没有数字就取第一段
  const body = parts.find((p) => /\d/.test(p)) || parts[0]
  const m = body.match(/^[A-Za-z]+/)
  return m ? m[0].toUpperCase() : '其他'
}

const productGroups = computed(() => {
  const map = new Map()
  for (const c of contracts.value) {
    const code = productOf(c.symbol)
    let g = map.get(code)
    if (!g) {
      g = { code, label: PRODUCT_NAMES[code.toLowerCase()] || '', contracts: [], fileCount: 0, tickCount: 0, size: 0, days: new Set(), start: c.start, end: c.end, hasBs: true }
      map.set(code, g)
    }
    g.contracts.push(c)
    g.fileCount += c.fileCount
    g.tickCount += c.tickCount
    g.size += c.size
    c.days.forEach((d) => g.days.add(d))
    if (c.start < g.start) g.start = c.start
    if (c.end > g.end) g.end = c.end
    g.hasBs = g.hasBs && c.hasBs
  }
  const out = [...map.values()].map((g) => ({
    ...g,
    dayCount: g.days.size,
    // 合约由新到旧：交割月份晚的在前（fu2710 在 fu2611 上面）。代码里的数字是 YYMM，自然排序后倒序即可
    contracts: g.contracts.slice().sort((a, b) => b.symbol.localeCompare(a.symbol, undefined, { numeric: true }))
  }))
  out.sort((a, b) => a.code.localeCompare(b.code))
  return out
})

// 分页：以「品种」一级行为单位（展开的合约 / 文件跟随所属品种）
const { page: marketPage, pageSize: marketPageSize, paged: pagedProductGroups } = usePager(productGroups)

const toggleProduct = (code) => {
  const i = expandedProducts.value.indexOf(code)
  if (i >= 0) expandedProducts.value.splice(i, 1)
  else expandedProducts.value.push(code)
}

// 删除整个品种：把它名下所有合约依次删掉
async function removeProduct(g) {
  try {
    await ElMessageBox.confirm(
      `确定要删除品种「${g.code}${g.label ? ' ' + g.label : ''}」吗？将删除它名下 ${g.contracts.length} 个合约、${g.fileCount} 份数据（${g.tickCount.toLocaleString()} 笔 tick）。原始 CSV 导入后没有保留，删除后需要重新导入，此操作不可恢复。`,
      '删除品种',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  let ok = 0
  let failed = 0
  for (const c of g.contracts) {
    try {
      await deleteDepthContract(c.symbol)
      ok++
    } catch (error) {
      if (!error?.response?.data?.fileMissing) failed++
    }
  }
  if (failed) notify.warning(`已删除 ${ok} 个合约，${failed} 个删除失败`)
  else notify.success(`已删除品种 ${g.code}（${ok} 个合约）`)
  loadContracts()
}

const formatDateTime = (sec) => {
  const d = new Date(sec * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const formatSize = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`)
const formatMtime = (s) => {
  const d = new Date(s * 1000)
  const p = (v) => String(v).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const dayRange = (days) => (!days.length ? '' : days.length === 1 ? days[0] : `${days[0]} ~ ${days[days.length - 1]}（${days.length} 天）`)

// 后端给的可读提示（silent 请求不会弹全局提示）
function errorText(error, fallback) {
  const data = error?.response?.data
  if (data?.message) return data.message
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (error?.request && !error?.response) return '无法连接后端服务'
  const status = error?.response?.status
  if (status === 404 || status === 405) return `${fallback}：后端不支持这个操作（HTTP ${status}），可能是后端版本过旧，请重启后端`
  if (status) return `${fallback}（HTTP ${status}）`
  return error?.message ? `${fallback}：${error.message}` : fallback
}

async function loadContracts() {
  loading.value = true
  try {
    const res = await getDepthContracts()
    contracts.value = res.contracts || []
    unrecognized.value = res.unrecognized || []
    dir.value = res.dir || dir.value
    migration.value = res.migration || { running: false, total: 0, done: 0, current: '', pending: 0 }
    scheduleMigrationPoll()
    if (expanded.value && !contracts.value.some((c) => c.symbol === expanded.value)) expanded.value = ''
    expandedProducts.value = expandedProducts.value.filter((code) => contracts.value.some((c) => productOf(c.symbol) === code))
  } catch (error) {
    contracts.value = []
    unrecognized.value = []
    notify.error(errorText(error, '读取合约列表失败'))
  } finally {
    loading.value = false
  }
}

const toggle = (symbol) => {
  expanded.value = expanded.value === symbol ? '' : symbol
}

// 迁移进行中：每 2 秒刷新一次列表，直到迁移结束（已迁移的数据随进度陆续出现）。离开页面时停掉。
function scheduleMigrationPoll() {
  clearTimeout(migrationTimer)
  if (!migration.value.running) return
  migrationTimer = window.setTimeout(() => { if (!loading.value) loadContracts(); else scheduleMigrationPoll() }, 2000)
}
onBeforeUnmount(() => clearTimeout(migrationTimer))

// ---------- 「已导入」一目了然：每个合约已导入的交易日，折叠成连续区间 ----------
// 相邻两个已导入日之间没有「缺失的交易日」就算同一段（只隔着周末 / 法定节假日，如国庆）；
// 中间有交易日没导入就断开，缺的日子在后面单独列出。缺失信息来自后端交易日历（c.missingDays）；
// 日历不可用（missingDays 为 null）时退回「只隔周末才算同一段」，这时漏导入的工作日也会断开，只是分不清是节假日还是漏导。
const parseDay = (s) => new Date(`${s}T00:00:00`)
const hasWeekdayBetween = (a, b) => {
  const d = parseDay(a)
  const end = parseDay(b)
  d.setDate(d.getDate() + 1)
  for (; d < end; d.setDate(d.getDate() + 1)) {
    const w = d.getDay()
    if (w !== 0 && w !== 6) return true
  }
  return false
}
const joinRanges = (days, isBreak) => {
  if (!days?.length) return ''
  const out = []
  let start = days[0]
  let prev = days[0]
  for (let i = 1; i < days.length; i++) {
    if (!isBreak(prev, days[i])) { prev = days[i]; continue }
    out.push(start === prev ? start : `${start} ~ ${prev}`)
    start = prev = days[i]
  }
  out.push(start === prev ? start : `${start} ~ ${prev}`)
  return out.join('、')
}
const dayCompact = (c) => {
  const missing = c.missingDays
  if (!missing) return joinRanges(c.days, hasWeekdayBetween)
  // 两个已导入日之间有缺失的交易日就断开（missing 升序，二分太重，列表很短直接 some）
  return joinRanges(c.days, (a, b) => missing.some((m) => m > a && m < b))
}
// 缺失的交易日折叠成区间，如 2026-10-21 ~ 2026-10-23；连续性按「已导入 + 缺失」合起来的交易日序列判断
const missingCompact = (c) => {
  const missing = c.missingDays
  if (!missing?.length) return ''
  const all = [...c.days, ...missing].sort()
  const miss = new Set(missing)
  const ranges = []
  let i = 0
  while (i < all.length) {
    if (!miss.has(all[i])) { i++; continue }
    let j = i
    while (j + 1 < all.length && miss.has(all[j + 1])) j++
    ranges.push(i === j ? all[i] : `${all[i]} ~ ${all[j]}`)
    i = j + 1
  }
  return ranges.join('、')
}

// ---------- 导入：两步（先选文件加入待导入列表 -> 点「开始导入」逐个上传） ----------
// 任务状态：pending 待导入 / running 导入中（带上传进度）/ ok / skip / error
let taskSeq = 0
const singleImporting = ref(false)
const singlePendingCount = computed(() => tasks.value.filter((t) => t.status === 'pending').length)
const singleDoneCount = computed(() => tasks.value.filter((t) => ['ok', 'skip', 'error'].includes(t.status)).length)
const singleSummary = computed(() => importSummary(tasks.value))

function taskIcon(status) {
  return { ok: '✓', error: '✕', skip: '–', running: '…', pending: '○' }[status] || '…'
}

function importSummary(list) {
  const n = (s) => list.filter((t) => t.status === s).length
  const parts = [`共 ${list.length} 个`]
  if (n('pending')) parts.push(`待导入 ${n('pending')}`)
  if (n('running')) parts.push(`导入中 ${n('running')}`)
  if (n('ok')) parts.push(`成功 ${n('ok')}`)
  if (n('skip')) parts.push(`跳过 ${n('skip')}`)
  if (n('error')) parts.push(`失败 ${n('error')}`)
  return parts.join(' · ')
}

/** 选文件：只加入待导入列表（同名且还没开始导入的不重复加） */
function handleFileChange(uploadFile) {
  const file = uploadFile.raw
  if (!file) return
  // 同复盘：清掉组件内部列表和原生 input，否则再选同一个文件不会触发 change
  uploadRef.value?.clearFiles()
  const nativeInput = /** @type {HTMLInputElement | null} */ (document.querySelector('.db-single .db-upload input[type=file]'))
  if (nativeInput) nativeInput.value = ''

  if (tasks.value.some((t) => t.status === 'pending' && t.file?.name === file.name && t.file?.size === file.size)) return
  tasks.value = [...tasks.value, { id: ++taskSeq, name: file.name, size: file.size, file, status: 'pending', percent: 0, message: '待导入' }]
}

function removeTask(id) {
  tasks.value = tasks.value.filter((t) => t.id !== id)
}

function clearTasks() {
  tasks.value = tasks.value.filter((t) => t.status === 'pending' || t.status === 'running')
}

/** 点「开始导入」：待导入的文件按顺序逐个上传 + 入库；同名文件逐个询问是否覆盖 */
async function startSingleImport() {
  if (singleImporting.value) return
  singleImporting.value = true
  try {
    for (const task of tasks.value.filter((t) => t.status === 'pending')) {
      if (!tasks.value.includes(task)) continue
      await importOne(task.file, task)
    }
  } finally {
    singleImporting.value = false
    loadContracts()
  }
}

async function importOne(file, task) {
  const upd = (status, message) => { task.status = status; task.message = message }
  const onProgress = (p) => {
    task.percent = p
    task.message = p >= 100 ? '上传完成，正在解析并入库...' : `上传中 ${p}%`
  }
  task.percent = 0
  upd('running', '上传中 0%')
  try {
    let res
    try {
      res = await uploadDepthFile(file, false, onProgress)
    } catch (error) {
      if (error?.response?.status !== 409 || !error.response.data?.exists) throw error
      const name = error.response.data.name || file.name
      task.name = name
      try {
        await ElMessageBox.confirm(`这份数据已经导入过：「${name}」（本次文件「${file.name}」），是否覆盖？`, '数据已导入', {
          confirmButtonText: '覆盖', cancelButtonText: '跳过', type: 'warning'
        })
      } catch {
        upd('skip', '已导入过，已跳过')
        return
      }
      task.percent = 0
      upd('running', '正在覆盖...')
      res = await uploadDepthFile(file, true, onProgress)
    }
    const extra = res.warnings?.length ? `（${res.warnings[0]}）` : ''
    if (res.savedName) task.name = res.savedName
    task.percent = 100
    upd('ok', `${res.symbol} · ${res.tickCount.toLocaleString()} 笔 · ${res.days.length} 个交易日${res.hasBs ? '' : ' · 无 BS 列'}${extra}`)
  } catch (error) {
    upd('error', errorText(error, '导入失败'))
  }
}

// ---------- 导入方式 + 批量导入：全量压缩包 -> 指定品种 ----------
// 批量导入的状态和轮询放在 store（stores/depthImport.js），不随页面销毁：导入中途切到别的页面再回来，进度还在
const marketImportVisible = ref(false)   // 「导入历史行情」弹窗
const importMode = ref('bulk')   // bulk = 批量导入，single = 单个导入
const bulkUploadRef = ref(null)
const imp = useDepthImportStore()

// 已选品种：只留字母并转小写、去重（和后端 normalize_products 一致）；输入框里手敲的非法代码会被过滤掉
const bulkProducts = computed(() => {
  /** @type {string[]} */
  const out = []
  for (const raw of imp.products || []) {
    const p = String(raw || '').trim().toLowerCase()
    if (/^[a-z]{1,4}$/.test(p) && !out.includes(p)) out.push(p)
  }
  return out
})
const bulkFails = computed(() => (imp.result?.items || []).filter((i) => i.status === 'failed'))

// 已选品种标签：常量表里有的显示「名称（代码）」，没有的（手敲创建）显示原样
function productLabel(value) {
  const code = String(value || '').trim().toLowerCase()
  return PRODUCT_NAMES[code] ? `${PRODUCT_NAMES[code]}（${code}）` : String(value ?? '')
}

// 最近使用的品种（最新在前，最多 5 个，存 localStorage）：每次开始批量导入时记录，下拉框顶部据此置顶
const RECENT_PRODUCTS_KEY = 'database.recentProducts'
const RECENT_PRODUCTS_MAX = 5
function loadRecentProducts() {
  try {
    const arr = JSON.parse(localStorage.getItem(RECENT_PRODUCTS_KEY) || '[]')
    return Array.isArray(arr) ? arr.filter((s) => typeof s === 'string').slice(0, RECENT_PRODUCTS_MAX) : []
  } catch {
    return []
  }
}
const recentProducts = ref(loadRecentProducts())
// 一次导入选了多个品种：按所选顺序整体提到最前，原有的顺延，去重后截断
function recordRecentProducts(list) {
  recentProducts.value = [...list, ...recentProducts.value.filter((p) => !list.includes(p))]
    .slice(0, RECENT_PRODUCTS_MAX)
  localStorage.setItem(RECENT_PRODUCTS_KEY, JSON.stringify(recentProducts.value))
}
// 常量表里没有的品种（用户手敲创建的）也能进最近使用，名称显示代码本身
const recentProductOptions = computed(() =>
  recentProducts.value.map((v) => ({ value: v, label: PRODUCT_NAMES[v] || v.toUpperCase() }))
)
const otherProductOptions = computed(() => {
  const recent = new Set(recentProducts.value)
  return FUTURES_PRODUCTS.filter((p) => !recent.has(p.value))
})

// 第 1 步：选压缩包（.zip / .rar，可多个，可多次追加），只记下文件，不上传
const BULK_EXT_RE = /\.(zip|rar)$/i
const bulkFiles = ref(/** @type {File[]} */ ([]))
const bulkTotalSize = computed(() => bulkFiles.value.reduce((s, f) => s + f.size, 0))
// 有问题的压缩包（打不开 / 损坏 / 没有所选品种）：结果里单独列出，不和合约级的失败混在一起
const badArchives = computed(() => (imp.result?.archives || []).filter((a) => !a.ok))

// el-upload 开了 multiple 后，一次选 N 个文件会触发 N 次 on-change；这里每次追加一个，按「文件名 + 大小」去重。
// 选完 / 追加后立刻清空 el-upload 内部的文件列表和原生 input 的值，这样同一个文件被移除后还能再次选择。
function handleBulkFileChange(uploadFile) {
  const file = uploadFile.raw
  if (!file || imp.busy) return
  bulkUploadRef.value?.clearFiles()
  const nativeInput = /** @type {HTMLInputElement | null} */ (document.querySelector('.db-bulk-upload input[type=file]'))
  if (nativeInput) nativeInput.value = ''

  if (!BULK_EXT_RE.test(file.name)) {
    notify.warning(`「${file.name}」不是 .zip / .rar 压缩包，已忽略`)
    return
  }
  if (bulkFiles.value.some((f) => f.name === file.name && f.size === file.size)) return
  bulkFiles.value = [...bulkFiles.value, file]
}

function removeBulkFile(file) {
  if (imp.busy) return
  bulkFiles.value = bulkFiles.value.filter((f) => f !== file)
}

// 第 2 步：点「开始导入」才上传并导入，进度条显示在弹窗里
function startBulkImport() {
  const files = bulkFiles.value
  if (!files.length || imp.busy) return
  if (!bulkProducts.value.length) {
    notify.warning('请先选择品种')
    return
  }
  imp.products = bulkProducts.value   // 提交规范化后的品种列表
  recordRecentProducts(bulkProducts.value)
  imp.start([...files])               // 不 await：任务在 store 里跑，离开页面也不受影响
}

// 弹窗里「导入中」状态：批量走 store，单个走本页队列（导入中不允许关闭弹窗 / 切换方式）
const marketImporting = computed(() => imp.busy || singleImporting.value)
const marketHasResult = computed(() => !!imp.result || singleDoneCount.value > 0)

// 弹窗关闭（动画结束后）：恢复到初始状态，下次打开是干净的。导入进行中不会清（此时弹窗也关不掉，
// 这里的判断只是兜底），已经在后台跑的任务不受影响。
function resetMarketImport() {
  if (marketImporting.value) return
  importMode.value = 'bulk'
  bulkFiles.value = []
  tasks.value = []
  imp.reset()
}

// 任务成功结束（页面还在时）：提示 + 刷新合约列表。离开页面期间结束的，回来时 onMounted 会重新加载列表
watch(() => imp.finishedSeq, () => {
  const res = imp.result
  if (!res) return
  const ok = res.imported + res.overwritten
  if (res.failed) notify.warning(`导入完成：成功 ${ok} 份，失败 ${res.failed} 份`)
  else notify.success(`导入完成：新增 ${res.imported} 份，覆盖 ${res.overwritten} 份，跳过 ${res.skipped} 份`)
  loadContracts()
})

// ---------- 删除 ----------
async function removeContract(c) {
  try {
    await ElMessageBox.confirm(
      `确定要删除合约「${c.symbol}」吗？将删除它名下已导入的 ${c.fileCount} 份数据（${c.dayCount} 个交易日、${c.tickCount.toLocaleString()} 笔 tick）。原始 CSV 导入后没有保留，删除后需要重新导入，此操作不可恢复。`,
      '删除合约',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  try {
    await deleteDepthContract(c.symbol)
    notify.success(`已删除 ${c.symbol}`)
  } catch (error) {
    if (!error?.response?.data?.fileMissing) notify.error(errorText(error, '删除失败'))
  }
  loadContracts()
}

async function removeFile(name) {
  try {
    await ElMessageBox.confirm(`确定要删除数据「${name}」吗？原始 CSV 导入后没有保留，删除后需要重新导入。`, '删除数据', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
  } catch {
    return
  }
  try {
    await deleteDepthFile(name)
    notify.success(`已删除 ${name}`)
  } catch (error) {
    if (!error?.response?.data?.fileMissing) notify.error(errorText(error, '删除失败'))
  }
  loadContracts()
}

async function removeUnrecognized(name) {
  try {
    await ElMessageBox.confirm(`确定要删除无法识别的文件「${name}」吗？`, '删除文件', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
  } catch {
    return
  }
  try {
    await deleteDepthUnrecognized(name)
    notify.success(`已删除 ${name}`)
  } catch (error) {
    if (!error?.response?.data?.fileMissing) notify.error(errorText(error, '删除失败'))
  }
  loadContracts()
}

// ==================== 交易记录（交易复盘的文件） ====================
const reviewUploadRef = ref(null)
const reviewImportVisible = ref(false)   // 「导入交易记录」弹窗
const reviewLoading = ref(false)
const reviewDir = ref('review_files')
const reviewFiles = ref([])
const reviewTasks = ref([])
// 弹窗里的文件列表按导入顺序倒序显示（最后导入的在第一行）。
// 只在显示层反转：reviewTasks 本身保持添加顺序，导入循环依赖它按顺序逐个处理
const reviewTasksDesc = computed(() => [...reviewTasks.value].reverse())
// 导入中的文件数（弹窗关掉后，按钮上仍能看到进度）
const reviewImporting = ref(false)
const reviewRunning = computed(() => reviewTasks.value.filter((t) => t.status === 'running').length)
const reviewPendingCount = computed(() => reviewTasks.value.filter((t) => t.status === 'pending').length)
const reviewDoneCount = computed(() => reviewTasks.value.filter((t) => ['ok', 'skip', 'error'].includes(t.status)).length)
const reviewSummary = computed(() => importSummary(reviewTasks.value))

const reviewTradeTotal = computed(() => reviewFiles.value.reduce((s, f) => s + (f.tradeCount || 0), 0))
const reviewSizeTotal = computed(() => reviewFiles.value.reduce((s, f) => s + f.size, 0))

// ---------- 批量选择 / 批量删除 ----------
const selectedReview = ref([])        // 已勾选的文件名
const reviewDeleting = ref(false)
// 只统计当前列表里还存在的文件（刷新后被删掉的不算）
const selectedReviewNames = computed(() => selectedReview.value.filter((n) => reviewFiles.value.some((f) => f.name === n)))
// 分页：表头全选只作用于当前页；跨页勾选的项保留，批量删除作用于全部已勾选
const { page: reviewPage, pageSize: reviewPageSize, paged: pagedReviewFiles } = usePager(reviewFiles)
const reviewAllChecked = computed(() => pagedReviewFiles.value.length > 0 && pagedReviewFiles.value.every((f) => selectedReview.value.includes(f.name)))
const reviewIndeterminate = computed(() => pagedReviewFiles.value.some((f) => selectedReview.value.includes(f.name)) && !reviewAllChecked.value)

function toggleReviewSelect(name) {
  if (reviewDeleting.value) return
  const i = selectedReview.value.indexOf(name)
  if (i >= 0) selectedReview.value.splice(i, 1)
  else selectedReview.value.push(name)
}

function toggleAllReview(checked) {
  const pageNames = pagedReviewFiles.value.map((f) => f.name)
  selectedReview.value = checked
    ? [...new Set([...selectedReview.value, ...pageNames])]
    : selectedReview.value.filter((n) => !pageNames.includes(n))
}

// 按交易日由新到旧排序：取每个文件里最晚的交易日；没有交易日的（解析失败）排最后，同日按文件名倒序
function sortByTradingDayDesc(files) {
  const latest = (f) => (f.days?.length ? [...f.days].sort().at(-1) : '')
  return [...files].sort((a, b) => {
    const da = latest(a)
    const db = latest(b)
    if (da !== db) return da < db ? 1 : -1
    return b.name.localeCompare(a.name)
  })
}

async function loadReviewFiles() {
  reviewLoading.value = true
  try {
    const res = await getReviewFilesDetail()
    reviewFiles.value = sortByTradingDayDesc(res.files || [])
    reviewDir.value = res.dir || reviewDir.value
  } catch (error) {
    reviewFiles.value = []
    notify.error(errorText(error, '读取交易记录列表失败'))
  } finally {
    selectedReview.value = selectedReviewNames.value   // 去掉列表里已不存在的选中项
    reviewLoading.value = false
  }
}

let reviewTaskSeq = 0

/** 选文件：只加入待导入列表，不上传 */
function handleReviewFileChange(uploadFile) {
  const file = uploadFile.raw
  if (!file) return
  reviewUploadRef.value?.clearFiles()
  const nativeInput = /** @type {HTMLInputElement | null} */ (document.querySelector('.review-db-upload input[type=file]'))
  if (nativeInput) nativeInput.value = ''

  if (reviewTasks.value.some((t) => t.status === 'pending' && t.file?.name === file.name && t.file?.size === file.size)) return
  reviewTasks.value = [...reviewTasks.value, { id: ++reviewTaskSeq, name: file.name, size: file.size, file, status: 'pending', percent: 0, message: '待导入' }]
}

function removeReviewTask(id) {
  reviewTasks.value = reviewTasks.value.filter((t) => t.id !== id)
}

// 弹窗关闭（动画结束后）：清空文件列表，下次打开是干净的；导入进行中不清
function resetReviewImport() {
  if (reviewImporting.value) return
  reviewTasks.value = []
}

function clearReviewTasks() {
  reviewTasks.value = reviewTasks.value.filter((t) => t.status === 'pending' || t.status === 'running')
}

/** 点「开始导入」：待导入的文件按顺序逐个上传 + 解析入库；重复文件逐个询问是否替换 */
async function startReviewImport() {
  if (reviewImporting.value) return
  reviewImporting.value = true
  try {
    for (const task of reviewTasks.value.filter((t) => t.status === 'pending')) {
      if (!reviewTasks.value.includes(task)) continue
      await importReviewOne(task.file, task)
    }
  } finally {
    reviewImporting.value = false
  }
}
async function importReviewOne(file, task) {
  const upd = (status, message) => { task.status = status; task.message = message }
  const onProgress = (p) => {
    task.percent = p
    task.message = p >= 100 ? '上传完成，正在解析并保存...' : `上传中 ${p}%`
  }
  task.percent = 0
  upd('running', '上传中 0%')
  try {
    let res
    try {
      res = await uploadReviewFile(file, false, onProgress)
    } catch (error) {
      if (error?.response?.status !== 409 || !error.response.data?.exists) throw error
      // 重复 = 同名，或已有文件包含新文件的任一交易日。确认后后端先保存新文件，再删除这些旧文件
      const conflicts = error.response.data.conflicts || []
      const lines = conflicts.length
        ? conflicts.map((c) => `「${c.name}」${c.days?.length ? `（${c.days.join('、')}）` : ''}`).join('、')
        : `「${error.response.data.name || file.name}」`
      try {
        await ElMessageBox.confirm(`文件重复：${lines} 与「${file.name}」同名或包含相同交易日。是否删除旧文件并导入新文件？`, '文件重复', {
          confirmButtonText: '删除旧文件并导入', cancelButtonText: '跳过', type: 'warning'
        })
      } catch {
        upd('skip', '已存在，已跳过')
        return
      }
      task.percent = 0
      upd('running', '正在替换旧数据...')
      res = await uploadReviewFile(file, true, onProgress)
    }
    const extra = res.warnings?.length ? `（${res.warnings[0]}）` : ''
    task.percent = 100
    upd('ok', `${res.tradeCount} 手成交 · ${res.products.length} 个品种${extra}`)
    await loadReviewFiles()
  } catch (error) {
    upd('error', errorText(error, '导入失败'))
  }
}

async function removeReviewFile(name) {
  try {
    await ElMessageBox.confirm(`确定要删除交易记录文件「${name}」吗？此操作不可恢复。`, '删除文件', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
  } catch {
    return
  }
  try {
    await deleteReviewFile(name)
    notify.success(`已删除 ${name}`)
  } catch (error) {
    if (!error?.response?.data?.fileMissing) notify.error(errorText(error, '删除失败'))
  }
  loadReviewFiles()
}

// 批量删除：逐个调用单文件删除接口（文件已不存在视为已删除）
async function removeSelectedReviewFiles() {
  const names = [...selectedReviewNames.value]
  if (!names.length || reviewDeleting.value) return
  const preview = names.slice(0, 5).map((n) => `「${n}」`).join('、') + (names.length > 5 ? ` 等 ${names.length} 个文件` : '')
  try {
    await ElMessageBox.confirm(`确定要删除选中的 ${names.length} 个交易记录文件吗？${preview}。此操作不可恢复。`, '批量删除', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
  } catch {
    return
  }
  reviewDeleting.value = true
  let ok = 0
  const failed = []
  for (const name of names) {
    try {
      await deleteReviewFile(name)
      ok++
    } catch (error) {
      if (error?.response?.data?.fileMissing) ok++
      else failed.push(name)
    }
  }
  reviewDeleting.value = false
  if (failed.length) {
    notify.warning(`已删除 ${ok} 个文件，${failed.length} 个删除失败：${failed.join('、')}`)
  } else {
    notify.success(`已删除 ${ok} 个文件`)
  }
  await loadReviewFiles()
}

// 备份面板导入完成后：复盘文件和行情库都可能变了，两个标签页的列表一并刷新
function onBackupImported() {
  loadReviewFiles()
  loadContracts()
}

onMounted(() => {
  loadReviewFiles()
  loadContracts()
  imp.restore()   // 导入进行中时离开又回来 / 应用被刷新：接管后端正在跑的任务，继续显示进度
})
</script>

<style scoped>
@import '@/styles/Database.css';
</style>

<style>
@import '@/styles/DatabasePopper.css';
</style>
