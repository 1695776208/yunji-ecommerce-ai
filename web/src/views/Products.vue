<template>
  <div class="page-container">
    <PageHeader title="商品与库存" subtitle="多平台商品统一管理，支持图片上传、手动录入与 Excel 一键导入">
      <template #actions>
        <el-button :icon="Download" @click="openCollect">拼多多采集</el-button>
        <el-button :icon="Upload" @click="openImport">Excel 一键导入</el-button>
        <el-button type="primary" :icon="Plus" @click="openCreate">新增商品</el-button>
      </template>
    </PageHeader>

    <div class="stat-grid">
      <StatCard label="商品总数" :value="products.length" icon="Goods" hint="已录入全平台 SKU" />
      <StatCard label="当前在售" :value="productStats.onSale" icon="CircleCheck" tone="success" :hint="`下架 ${productStats.offSale} 件`" />
      <StatCard label="低库存预警" :value="productStats.lowStock" icon="WarningFilled" tone="warn" hint="库存 < 100 件" />
      <StatCard label="已售罄" :value="productStats.zeroStock" icon="Box" tone="danger" hint="库存为 0，需补货" />
    </div>

    <div class="card">
      <div class="toolbar">
        <el-input v-model="keyword" placeholder="搜索商品名称 / ID" clearable style="width: 260px" :prefix-icon="Search" />
        <el-select v-model="platform" placeholder="全部平台" clearable style="width: 132px">
          <el-option v-for="p in platformOptions" :key="p" :label="p" :value="p" />
        </el-select>
        <el-select v-model="stockFilter" placeholder="库存状态" clearable style="width: 140px">
          <el-option label="低库存 (<100)" value="low" />
          <el-option label="无库存 (0)" value="zero" />
        </el-select>
        <el-button @click="load" :icon="Search">刷新</el-button>
        <div class="toolbar-spacer" />
        <span class="muted">筛选结果 {{ filtered.length }} 件</span>
      </div>

      <el-table :data="pagedProducts" stripe style="width: 100%">
        <el-table-column label="商品信息" min-width="280">
          <template #default="{ row }">
            <div style="display: flex; align-items: center; gap: 10px">
              <el-image :src="row.image" style="width: 46px; height: 46px; min-width: 46px; flex-shrink: 0; border-radius: 6px" fit="cover" />
              <div style="min-width: 0; flex: 1">
                <div style="font-weight: 600">{{ row.title }}</div>
                <div class="muted" style="font-size: 12px">
                  {{ row.id }} · {{ row.source }}
                  <span v-if="row.supplier"> · {{ row.supplier }}</span>
                </div>
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="platform" label="平台" width="100">
          <template #default="{ row }"><el-tag size="small" effect="plain">{{ row.platform }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="price" label="售价" width="90" sortable>
          <template #default="{ row }">¥{{ row.price }}</template>
        </el-table-column>
        <el-table-column prop="cost" label="成本" width="90" sortable>
          <template #default="{ row }">¥{{ row.cost }}</template>
        </el-table-column>
        <el-table-column prop="stock" label="库存" width="100" sortable>
          <template #default="{ row }">
            <span :style="{ color: row.stock < 100 ? '#e74c3c' : '#1f2437', fontWeight: row.stock < 100 ? 700 : 400 }">{{ row.stock }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="sales" label="销量" width="100" sortable />
        <el-table-column prop="status" label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === '在售' ? 'success' : 'info'" size="small">{{ row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="180">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
            <el-button link type="primary" size="small" @click="$router.push('/content')">生成内容</el-button>
            <el-button link type="danger" size="small" @click="toggleStatus(row)">{{ row.status === '在售' ? '下架' : '上架' }}</el-button>
          </template>
        </el-table-column>
      </el-table>
      <TablePager
        v-model:page="page"
        v-model:pageSize="pageSize"
        :total="filtered.length"
        :page-sizes="[10, 20, 50, 100]"
        label="件商品"
      />
    </div>

    <!-- Excel 一键导入 -->
    <el-dialog v-model="importVisible" title="Excel 一键导入商品" width="860px" :close-on-click-modal="false">
      <el-steps :active="importStep" finish-status="success" simple style="margin-bottom: 16px">
        <el-step title="选择表格" />
        <el-step title="确认字段" />
        <el-step title="导入结果" />
      </el-steps>

      <!-- 第 1 步：选文件 -->
      <div v-if="importStep === 0">
        <el-upload
          drag
          action="#"
          :auto-upload="false"
          :show-file-list="false"
          accept=".xlsx,.xlsm"
          :on-change="onPickExcel"
        >
          <el-icon class="el-icon--upload"><Upload /></el-icon>
          <div class="el-upload__text">把 1688 导出的 .xlsx 拖到这里，或<em>点击选择</em></div>
          <template #tip>
            <div class="muted" style="font-size: 12px; margin-top: 8px; line-height: 1.7">
              表头需在第 1 行。必需列：<b>标题</b>、<b>价格</b>；可选列：产品ID、产品链接、图片链接、月销件数、店铺名称、库存、类目、详情。<br />
              只支持 .xlsx（.xls 旧格式或 .csv 请先另存为 .xlsx），≤ 20MB。
            </div>
          </template>
        </el-upload>

        <el-form label-width="110px" style="margin-top: 18px">
          <el-form-item label="加价率">
            <el-input-number v-model="importOpts.markup" :min="0" :max="10" :step="0.05" :precision="2" />
            <span class="muted" style="margin-left: 10px; font-size: 12px">
              售价 = 拿货价 × (1 + 加价率)。默认 0，即售价等于拿货价，不凭空加价。
            </span>
          </el-form-item>
          <el-form-item label="默认库存">
            <el-input-number v-model="importOpts.defaultStock" :min="0" />
            <span class="muted" style="margin-left: 10px; font-size: 12px">
              表格里没有「库存」列时使用；默认 0，不编造库存。
            </span>
          </el-form-item>
          <el-form-item label="导入后状态">
            <el-radio-group v-model="importOpts.status">
              <el-radio value="下架">下架（建议，先补齐库存/详情）</el-radio>
              <el-radio value="在售">在售</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="重复商品">
            <el-radio-group v-model="importOpts.onConflict">
              <el-radio value="skip">跳过（保护已手工改过的数据）</el-radio>
              <el-radio value="update">用表格覆盖</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="主图">
            <el-switch v-model="importOpts.downloadImages" active-text="下载到本地（防 1688 图床防盗链裂图）" />
          </el-form-item>
        </el-form>
      </div>

      <!-- 第 2 步：预览 -->
      <div v-else-if="importStep === 1">
        <el-alert
          v-if="preview && !preview.canImport"
          type="error"
          :closable="false"
          show-icon
          title="表格缺少必需列，无法导入"
          :description="`缺少：${preview.missingRequired.join('、')}。当前表头：${preview.headers.join('、')}`"
          style="margin-bottom: 12px"
        />
        <el-alert
          v-for="(w, i) in preview?.warnings ?? []"
          :key="i"
          type="warning"
          :closable="false"
          show-icon
          :title="w"
          style="margin-bottom: 8px"
        />

        <div v-if="preview" class="muted" style="font-size: 12px; margin-bottom: 8px; line-height: 1.8">
          工作表 <b>{{ preview.sheetName }}</b> · 共 <b>{{ preview.totalRows }}</b> 行 ·
          已识别字段：{{ Object.entries(preview.mapping).map(([k, v]) => `${fieldLabel(k)}←${v}`).join('，') }}
          <br />
          <span v-if="preview.unmapped.length">
            未映射的 {{ preview.unmapped.length }} 列会原样留档，不丢弃：{{ preview.unmapped.join('、') }}
          </span>
        </div>

        <el-table :data="preview?.rows ?? []" size="small" max-height="320" border>
          <el-table-column prop="rowNo" label="行" width="52" />
          <el-table-column label="商品" min-width="220">
            <template #default="{ row }">
              <div style="display: flex; align-items: center; gap: 8px">
                <el-image :src="row.imageUrl" style="width: 36px; height: 36px; border-radius: 4px" fit="cover" />
                <span>{{ row.title || '（空）' }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="externalId" label="产品ID" width="120" />
          <el-table-column label="拿货价" width="80">
            <template #default="{ row }">¥{{ row.cost }}</template>
          </el-table-column>
          <el-table-column label="库存" width="70">
            <template #default="{ row }">
              <span v-if="row.stock === null" class="muted">无此列</span>
              <span v-else>{{ row.stock }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="supplier" label="供应商" width="140" show-overflow-tooltip />
          <el-table-column label="问题" width="130">
            <template #default="{ row }">
              <el-tag v-for="(p, i) in row.problems" :key="i" type="danger" size="small" style="margin-right: 4px">{{ p }}</el-tag>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="preview && preview.totalRows > preview.rows.length" class="muted" style="font-size: 12px; margin-top: 6px">
          仅预览前 {{ preview.rows.length }} 行，导入时会处理全部 {{ preview.totalRows }} 行。
        </div>
      </div>

      <!-- 第 3 步：结果 -->
      <div v-else>
        <el-result
          v-if="result"
          :icon="result.failed > 0 ? 'warning' : 'success'"
          :title="`导入完成：新建 ${result.created} 条，覆盖 ${result.updated} 条，跳过 ${result.skipped} 条，失败 ${result.failed} 条`"
          :sub-title="`主图下载成功 ${result.imageOk} 张，失败 ${result.imageFailed} 张 · 批次号 ${result.batch}`"
        />
        <el-table :data="result?.items ?? []" size="small" max-height="300" border>
          <el-table-column prop="rowNo" label="行" width="52" />
          <el-table-column label="商品" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.title }}</template>
          </el-table-column>
          <el-table-column label="结果" width="90">
            <template #default="{ row }">
              <el-tag :type="actionType(row.action)" size="small">{{ actionLabel(row.action) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="售价" width="80">
            <template #default="{ row }">{{ row.price !== undefined ? `¥${row.price}` : '-' }}</template>
          </el-table-column>
          <el-table-column label="说明" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.reason || row.imageNote || '' }}</template>
          </el-table-column>
        </el-table>
      </div>

      <template #footer>
        <el-button @click="importVisible = false">{{ importStep === 2 ? '关闭' : '取消' }}</el-button>
        <el-button v-if="importStep === 1" @click="importStep = 0">重选表格</el-button>
        <el-button
          v-if="importStep === 1"
          type="primary"
          :loading="importing"
          :disabled="!preview?.canImport"
          @click="runImport"
        >
          确认导入 {{ preview?.totalRows ?? 0 }} 条
        </el-button>
        <el-button v-if="importStep === 2 && result && result.created > 0" type="danger" plain :loading="undoing" @click="undoImport">
          撤销本次导入
        </el-button>
      </template>
    </el-dialog>

    <!-- 拼多多采集 -->
    <el-drawer v-model="collectVisible" title="拼多多商品采集" size="760px" :close-on-click-modal="false">
      <el-alert
        v-if="collectStatus && !collectStatus.configured"
        type="warning"
        :closable="false"
        show-icon
        title="未配置拼多多开放平台凭据，关键词搜索不可用"
        style="margin-bottom: 12px"
      >
        <div style="font-size: 12px; line-height: 1.8">
          缺 <b>{{ collectStatus.missing.join('、') }}</b>。<br />
          申请：open.pinduoduo.com → 创建应用 → 把 client_id / client_secret 写进 server/.env 后重启后端。<br />
          现在仍可用「粘贴链接」采集单条商品。
        </div>
      </el-alert>

      <el-tabs v-model="collectTab">
        <el-tab-pane label="关键词搜索" name="search">
          <div style="display: flex; gap: 8px; margin-bottom: 12px">
            <el-input
              v-model="collectKeyword"
              placeholder="如：316 保温杯"
              clearable
              @keyup.enter="runSearch"
            />
            <el-select v-model="collectSort" style="width: 130px">
              <el-option
                v-for="s in collectStatus?.sorts ?? []"
                :key="s.value"
                :label="s.label"
                :value="s.value"
              />
            </el-select>
            <el-button
              type="primary"
              :loading="searching"
              :disabled="!collectStatus?.configured"
              @click="runSearch"
            >搜索</el-button>
          </div>
          <el-table
            :data="collectList"
            v-loading="searching"
            height="400"
            size="small"
            @selection-change="onSelectionChange"
          >
            <el-table-column type="selection" width="42" />
            <el-table-column label="商品" min-width="260">
              <template #default="{ row }">
                <div style="display: flex; gap: 8px; align-items: center">
                  <el-image
                    :src="row.image"
                    style="width: 44px; height: 44px; border-radius: 6px; flex: none"
                    fit="cover"
                  />
                  <div style="min-width: 0">
                    <div style="font-weight: 600; font-size: 13px; line-height: 1.4">{{ row.title }}</div>
                    <div class="muted" style="font-size: 12px">
                      {{ row.mall }}<span v-if="row.salesTip"> · {{ row.salesTip }}</span>
                    </div>
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="拼单价" width="100">
              <template #default="{ row }">
                <div>¥{{ row.price }}</div>
                <div v-if="row.coupon" class="muted" style="font-size: 11px">券 ¥{{ row.coupon }}</div>
              </template>
            </el-table-column>
          </el-table>
          <div v-if="collectDropped > 0" class="muted" style="font-size: 12px; margin-top: 6px">
            有 {{ collectDropped }} 条缺失 goods_id，无法判重与生成链接，已自动剔除。
          </div>
        </el-tab-pane>

        <el-tab-pane label="粘贴链接" name="link">
          <el-input
            v-model="collectLinkText"
            type="textarea"
            :rows="4"
            placeholder="粘贴拼多多 App 的分享文案 / 商品链接 / 纯 goods_id 都行"
          />
          <div style="margin-top: 10px; display: flex; gap: 8px; align-items: center">
            <el-button type="primary" :loading="linkParsing" @click="runLinkParse">解析</el-button>
            <span class="muted" style="font-size: 12px">
              形如 mobile.yangkeduo.com/goods.html?goods_id=1234567890
            </span>
          </div>

          <div v-if="linkItem" class="card" style="margin-top: 14px; padding: 12px">
            <div style="display: flex; gap: 12px">
              <el-image
                :src="linkItem.image"
                style="width: 88px; height: 88px; border-radius: 8px; flex: none; background: #f5f6fa"
                fit="cover"
              />
              <div style="min-width: 0; flex: 1">
                <div style="font-weight: 600; line-height: 1.5">{{ linkItem.title }}</div>
                <div class="muted" style="font-size: 12px; margin-top: 4px">
                  goods_id {{ linkItem.goodsId }}
                  <span v-if="linkItem.salesTip"> · {{ linkItem.salesTip }}</span>
                </div>
                <div style="margin-top: 6px; font-size: 13px">
                  拼单价 <b>¥{{ linkItem.price }}</b>
                  <span v-if="linkItem.normalPrice" class="muted"> · 原价 ¥{{ linkItem.normalPrice }}</span>
                </div>
                <el-tag
                  v-for="(w, i) in linkItem.warnings ?? []"
                  :key="i"
                  type="warning"
                  size="small"
                  style="margin-top: 6px; margin-right: 6px"
                >{{ w }}</el-tag>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>

      <div class="card" style="margin-top: 14px; padding: 12px">
        <el-form label-width="96px" size="small">
          <el-form-item label="加价率">
            <el-input-number v-model="collectOpts.markup" :min="0" :max="10" :step="0.05" :precision="2" />
            <span class="muted" style="margin-left: 10px; font-size: 12px">
              售价 = 采集参考价 × (1 + 加价率)。默认 0，不凭空加价。
            </span>
          </el-form-item>
          <el-form-item label="库存">
            <el-input-number v-model="collectOpts.stock" :min="0" />
            <span class="muted" style="margin-left: 10px; font-size: 12px">
              采集接口不返回真实库存，默认 0，避免写上虚假可售量。
            </span>
          </el-form-item>
          <el-form-item label="导入后状态">
            <el-radio-group v-model="collectOpts.status">
              <el-radio value="下架">下架（建议，先补价与详情）</el-radio>
              <el-radio value="在售">在售</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="重复商品">
            <el-radio-group v-model="collectOpts.onConflict">
              <el-radio value="skip">跳过（保护已改过的数据）</el-radio>
              <el-radio value="update">用采集结果覆盖</el-radio>
            </el-radio-group>
          </el-form-item>
        </el-form>
      </div>

      <div v-if="collectResult" class="card" style="margin-top: 12px; padding: 12px">
        <el-result
          :icon="collectResult.failed > 0 ? 'warning' : 'success'"
          :title="`导入完成：新建 ${collectResult.created}，覆盖 ${collectResult.updated}，跳过 ${collectResult.skipped}，失败 ${collectResult.failed}`"
          :sub-title="`主图下载成功 ${collectResult.imageOk} 张，失败 ${collectResult.imageFailed} 张 · 批次 ${collectResult.batch}`"
        />
        <el-table :data="collectResult.items" size="small" max-height="220" border>
          <el-table-column label="商品" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.title }}</template>
          </el-table-column>
          <el-table-column label="结果" width="80">
            <template #default="{ row }">
              <el-tag :type="actionType(row.action)" size="small">{{ actionLabel(row.action) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="售价" width="80">
            <template #default="{ row }">{{ row.price !== undefined ? `¥${row.price}` : '-' }}</template>
          </el-table-column>
          <el-table-column label="说明" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.reason || row.warning || row.imageNote || '' }}</template>
          </el-table-column>
        </el-table>
      </div>

      <template #footer>
        <div style="display: flex; align-items: center; gap: 10px">
          <span class="muted" style="font-size: 12px">
            已选 {{ importTargets.length }} 条
          </span>
          <div style="flex: 1" />
          <el-button @click="collectVisible = false">关闭</el-button>
          <el-button
            v-if="collectResult && collectResult.created > 0"
            type="danger"
            plain
            :loading="collectUndoing"
            @click="undoCollect"
          >撤销本次导入</el-button>
          <el-button
            type="primary"
            :loading="collectImporting"
            :disabled="importTargets.length === 0"
            @click="runCollectImport"
          >导入 {{ importTargets.length }} 条</el-button>
        </div>
      </template>
    </el-drawer>

    <!-- 新增 / 编辑商品 -->
    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑商品' : '新增商品'" width="620px">
      <el-form label-width="86px">
        <el-form-item label="商品图片">
          <div>
            <el-upload
              action="#"
              :auto-upload="false"
              :show-file-list="false"
              accept="image/jpeg,image/png,image/webp,image/gif,image/bmp,.jpg,.jpeg,.png,.webp,.gif,.bmp"
              :on-change="onPickImage"
            >
              <div class="upload-box">
                <img v-if="form.image" :src="form.image" alt="商品图" />
                <div v-else class="upload-empty">
                  <el-icon><Plus /></el-icon>
                  <span>{{ uploading ? '上传中…' : '上传图片' }}</span>
                </div>
              </div>
            </el-upload>
            <div class="muted" style="font-size: 12px; margin-top: 4px">
              jpg / jpeg / png / webp / gif / bmp，≤ 10MB；数据库只存 URL，文件落在 server/data/uploads
            </div>
            <el-button v-if="form.image" link type="danger" size="small" @click="form.image = ''">移除图片</el-button>
          </div>
        </el-form-item>
        <el-form-item label="标题" required>
          <el-input v-model="form.title" placeholder="如：316 不锈钢保温杯 500ml" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="平台">
              <el-select v-model="form.platform" style="width: 100%">
                <el-option v-for="p in platforms" :key="p" :label="p" :value="p" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="来源">
              <el-select v-model="form.source" style="width: 100%">
                <el-option v-for="s in sources" :key="s" :label="s" :value="s" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="8">
            <el-form-item label="售价"><el-input-number v-model="form.price" :min="0" :precision="2" style="width: 100%" /></el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="成本"><el-input-number v-model="form.cost" :min="0" :precision="2" style="width: 100%" /></el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="库存"><el-input-number v-model="form.stock" :min="0" style="width: 100%" /></el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="商品参数 / 卖点">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            maxlength="1024"
            show-word-limit
            placeholder="如：容量 500ml，304 内胆，净重 260g，保温 6 小时。客服回答规格问题时会直接引用这里。"
          />
        </el-form-item>
        <el-form-item label="状态">
          <el-radio-group v-model="form.status">
            <el-radio value="在售">在售</el-radio>
            <el-radio value="下架">下架</el-radio>
          </el-radio-group>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">{{ editingId ? '保存' : '创建' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download, Plus, Search, Upload } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import StatCard from '@/components/StatCard.vue'
import TablePager from '@/components/TablePager.vue'
import { api, IS_MOCK, uploadExcel, uploadFile } from '@/api/client'
import { adaptProducts } from '@/api/adapters'
import { mockProducts } from '@/api/mock'
import type { ImportPreview, ImportResult, Product } from '@/types'

const keyword = ref('')
const platform = ref('')
const stockFilter = ref('')
const products = ref<Product[]>([])
const page = ref(1)
const pageSize = ref(10)

const platforms = ['拼多多', '1688', '小红书', '抖音', '微信公众号', '今日头条', '知乎']
const sources = ['手动录入', 'API 采集', '表格导入']

const dialogVisible = ref(false)
const editingId = ref('')
const saving = ref(false)
const uploading = ref(false)
const form = reactive({
  title: '',
  image: '',
  platform: '拼多多',
  price: 0,
  cost: 0,
  stock: 0,
  status: '在售' as '在售' | '下架',
  source: '手动录入',
  description: '',
})

function resetForm(row?: Product) {
  editingId.value = row?.id ?? ''
  form.title = row?.title ?? ''
  form.image = row?.image && !row.image.startsWith('data:') ? row.image : ''
  form.platform = row?.platform ?? '拼多多'
  form.price = row?.price ?? 0
  form.cost = row?.cost ?? 0
  form.stock = row?.stock ?? 0
  form.status = (row?.status as '在售' | '下架') ?? '在售'
  form.source = row?.source ?? '手动录入'
  form.description = row?.description ?? ''
}

function openCreate() {
  resetForm()
  dialogVisible.value = true
}

function openEdit(row: Product) {
  resetForm(row)
  dialogVisible.value = true
}

async function onPickImage(file: { raw?: File }) {
  const raw = file.raw
  if (!raw) return
  if (raw.size > 10 * 1024 * 1024) {
    ElMessage.error(`图片 ${(raw.size / 1024 / 1024).toFixed(1)}MB，超过 10MB 上限`)
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不会真的上传；切到真实后端后生效')
    return
  }
  uploading.value = true
  try {
    const up = await uploadFile('/uploads/image', raw)
    form.image = up.url
    ElMessage.success(`已上传 ${up.format.toUpperCase()} · ${(up.size / 1024).toFixed(0)}KB`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    uploading.value = false
  }
}

async function submit() {
  if (!form.title.trim()) {
    ElMessage.warning('标题不能为空')
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式：仅本地演示，不写库')
    dialogVisible.value = false
    return
  }
  saving.value = true
  try {
    const body = JSON.stringify({
      title: form.title.trim(),
      image: form.image,
      platform: form.platform,
      price: form.price,
      cost: form.cost,
      stock: form.stock,
      status: form.status,
      source: form.source,
      description: form.description,
    })
    if (editingId.value) {
      await api(`/products/${editingId.value}`, { method: 'PUT', body })
      ElMessage.success('已保存')
    } else {
      await api('/products', { method: 'POST', body })
      ElMessage.success('已创建')
    }
    dialogVisible.value = false
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    saving.value = false
  }
}

async function load() {
  if (IS_MOCK) {
    products.value = mockProducts
    return
  }
  const resp = await api<never>(`/products?size=200`)
  products.value = adaptProducts(resp)
}

onMounted(load)

async function toggleStatus(row: Product) {
  if (IS_MOCK) {
    row.status = row.status === '在售' ? '下架' : '在售'
    return
  }
  const target = row.status === '在售' ? '下架' : '在售'
  await api(`/products/${row.id}/status?status=${encodeURIComponent(target)}`, { method: 'PATCH' })
  ElMessage.success(`已${target}`)
  await load()
}

const platformOptions = computed(() => {
  const s = new Set(products.value.map((p) => p.platform).filter(Boolean))
  return s.size ? Array.from(s) : ['拼多多', '1688']
})

const productStats = computed(() => {
  const onSale = products.value.filter((p) => p.status === '在售').length
  const zeroStock = products.value.filter((p) => p.stock === 0).length
  const lowStock = products.value.filter((p) => p.stock > 0 && p.stock < 100).length
  return { onSale, offSale: products.value.length - onSale, lowStock, zeroStock }
})

const filtered = computed(() => products.value.filter((p) => {
  if (keyword.value && !p.title.includes(keyword.value) && !p.id.includes(keyword.value)) return false
  if (platform.value && p.platform !== platform.value) return false
  if (stockFilter.value === 'zero' && p.stock !== 0) return false
  if (stockFilter.value === 'low' && (p.stock === 0 || p.stock >= 100)) return false
  return true
}))

const pagedProducts = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})

watch([keyword, platform, stockFilter], () => {
  page.value = 1
})

// ---------- Excel 导入 ----------
const importVisible = ref(false)
const importStep = ref(0)
const excelFile = ref<File | null>(null)
const preview = ref<ImportPreview | null>(null)
const result = ref<ImportResult | null>(null)
const parsing = ref(false)
const importing = ref(false)
const undoing = ref(false)
const importOpts = reactive({
  markup: 0,
  defaultStock: 0,
  status: '下架' as '在售' | '下架',
  onConflict: 'skip' as 'skip' | 'update',
  downloadImages: true,
})

const FIELD_LABELS: Record<string, string> = {
  title: '标题', external_id: '产品ID', source_url: '产品链接', image_url: '图片链接',
  cost: '价格', stock: '库存', sales: '月销件数', supplier: '店铺名称',
  category: '类目', description: '详情',
}
const fieldLabel = (key: string) => FIELD_LABELS[key] ?? key

const ACTION_LABELS: Record<string, string> = { created: '新建', updated: '覆盖', skipped: '跳过', failed: '失败' }
const actionLabel = (action: string) => ACTION_LABELS[action] ?? action
const actionType = (action: string) =>
  action === 'created' ? 'success' : action === 'updated' ? 'warning' : action === 'skipped' ? 'info' : 'danger'

function openImport() {
  importStep.value = 0
  excelFile.value = null
  preview.value = null
  result.value = null
  importVisible.value = true
}

async function onPickExcel(file: { raw?: File }) {
  const raw = file.raw
  if (!raw) return
  if (!/\.(xlsx|xlsm)$/i.test(raw.name)) {
    ElMessage.error('只支持 .xlsx；.xls 旧格式或 .csv 请先另存为 .xlsx')
    return
  }
  if (raw.size > 20 * 1024 * 1024) {
    ElMessage.error(`表格 ${(raw.size / 1024 / 1024).toFixed(1)}MB，超过 20MB 上限`)
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不会真的解析；切到真实后端后生效')
    return
  }
  excelFile.value = raw
  parsing.value = true
  try {
    preview.value = await uploadExcel<ImportPreview>('/products/import/preview', raw)
    importStep.value = 1
  } catch (e) {
    excelFile.value = null
    ElMessage.error((e as Error).message)
  } finally {
    parsing.value = false
  }
}

async function runImport() {
  if (!excelFile.value) return
  importing.value = true
  try {
    result.value = await uploadExcel<ImportResult>('/products/import', excelFile.value, {
      markup: String(importOpts.markup),
      default_stock: String(importOpts.defaultStock),
      status: importOpts.status,
      platform: '1688',
      on_conflict: importOpts.onConflict,
      download_images: String(importOpts.downloadImages),
    })
    importStep.value = 2
    await load()
    ElMessage.success(`导入完成：新建 ${result.value.created} 条`)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    importing.value = false
  }
}

async function undoImport() {
  if (!result.value) return
  await ElMessageBox.confirm(
    `将删除本次导入新建的 ${result.value.created} 条商品（之前就存在的不会被删）。确定撤销？`,
    '撤销导入',
    { type: 'warning', confirmButtonText: '确认撤销', cancelButtonText: '取消' },
  )
  undoing.value = true
  try {
    const resp = await api<{ deleted: number }>(`/products/import/${result.value.batch}`, { method: 'DELETE' })
    ElMessage.success(`已撤销，删除 ${resp.deleted} 条`)
    importVisible.value = false
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    undoing.value = false
  }
}
// ---------- 拼多多采集 ----------
interface CollectGoods {
  goodsId: string
  goodsSign?: string
  title: string
  image: string
  price: number
  normalPrice: number
  coupon: number
  salesTip: string
  mall: string
  sourceUrl: string
  warnings?: string[]
}

interface CollectStatus {
  configured: boolean
  missing: string[]
  sorts: { value: number; label: string }[]
  linkMode: { available: boolean; reliable: boolean; note: string }
  tip: string
}

interface CollectImportResult {
  batch: string
  created: number
  updated: number
  skipped: number
  failed: number
  imageOk: number
  imageFailed: number
  items: { title: string; action: string; reason?: string; price?: number; warning?: string; imageNote?: string }[]
}

const collectVisible = ref(false)
const collectStatus = ref<CollectStatus | null>(null)
const collectTab = ref<'search' | 'link'>('search')
const collectKeyword = ref('')
const collectSort = ref(0)
const collectList = ref<CollectGoods[]>([])
const collectDropped = ref(0)
const collectSelected = ref<CollectGoods[]>([])
const collectLinkText = ref('')
const linkItem = ref<(CollectGoods & { goodsId: string }) | null>(null)
const searching = ref(false)
const linkParsing = ref(false)
const collectImporting = ref(false)
const collectUndoing = ref(false)
const collectResult = ref<CollectImportResult | null>(null)
const collectOpts = reactive({
  markup: 0,
  stock: 0,
  status: '下架' as '在售' | '下架',
  onConflict: 'skip' as 'skip' | 'update',
})

const importTargets = computed<CollectGoods[]>(() =>
  collectTab.value === 'link' ? (linkItem.value ? [linkItem.value] : []) : collectSelected.value,
)

async function openCollect() {
  collectVisible.value = true
  collectResult.value = null
  if (!collectStatus.value && !IS_MOCK) {
    try {
      collectStatus.value = await api<CollectStatus>('/collect/pdd/status')
    } catch (e) {
      ElMessage.error((e as Error).message)
    }
  }
}

function onSelectionChange(rows: CollectGoods[]) {
  collectSelected.value = rows
}

async function runSearch() {
  if (!collectKeyword.value.trim()) {
    ElMessage.warning('先输入关键词')
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不会真的请求拼多多')
    return
  }
  searching.value = true
  try {
    const resp = await api<{ items: CollectGoods[]; dropped: number }>('/collect/pdd/search', {
      method: 'POST',
      body: JSON.stringify({ keyword: collectKeyword.value.trim(), sort: collectSort.value }),
    })
    collectList.value = resp.items
    collectDropped.value = resp.dropped ?? 0
    if (!resp.items.length) ElMessage.info('没有搜到商品，换个关键词试试')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    searching.value = false
  }
}

async function runLinkParse() {
  if (!collectLinkText.value.trim()) {
    ElMessage.warning('先粘贴链接或分享文案')
    return
  }
  if (IS_MOCK) {
    ElMessage.info('Mock 模式不会真的抓取页面')
    return
  }
  linkParsing.value = true
  try {
    linkItem.value = await api<CollectGoods & { goodsId: string }>('/collect/pdd/link', {
      method: 'POST',
      body: JSON.stringify({ text: collectLinkText.value.trim() }),
    })
    ElMessage.success('解析成功')
  } catch (e) {
    linkItem.value = null
    // 后端会给可操作的原因（反爬/无 goods_id），直接透出，别自己再包装一层
    ElMessage.error((e as Error).message)
  } finally {
    linkParsing.value = false
  }
}

async function runCollectImport() {
  if (!importTargets.value.length) return
  collectImporting.value = true
  try {
    collectResult.value = await api<CollectImportResult>('/collect/pdd/import', {
      method: 'POST',
      body: JSON.stringify({
        items: importTargets.value.map((g) => ({
          goodsId: g.goodsId,
          goodsSign: g.goodsSign ?? '',
          title: g.title,
          image: g.image,
          price: g.price,
          normalPrice: g.normalPrice,
          salesTip: g.salesTip,
          mall: g.mall,
          sourceUrl: g.sourceUrl,
        })),
        markup: collectOpts.markup,
        stock: collectOpts.stock,
        status: collectOpts.status,
        platform: '拼多多',
        onConflict: collectOpts.onConflict,
      }),
    })
    ElMessage.success(`导入完成：新建 ${collectResult.value.created} 条`)
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    collectImporting.value = false
  }
}

async function undoCollect() {
  if (!collectResult.value) return
  await ElMessageBox.confirm(
    `将删除本次采集新建的 ${collectResult.value.created} 条商品（原来就存在的不动）。确定撤销？`,
    '撤销采集导入',
    { type: 'warning', confirmButtonText: '确认撤销', cancelButtonText: '取消' },
  )
  collectUndoing.value = true
  try {
    const resp = await api<{ deleted: number }>(`/collect/pdd/import/${collectResult.value.batch}`, {
      method: 'DELETE',
    })
    ElMessage.success(`已撤销，删除 ${resp.deleted} 条`)
    collectResult.value = null
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    collectUndoing.value = false
  }
}
</script>

<style scoped>
.upload-box {
  width: 96px;
  height: 96px;
  border: 1px dashed #d6d9e6;
  border-radius: 8px;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #fafbff;
  transition: border-color 0.2s;
}
.upload-box:hover {
  border-color: var(--brand, #6d7cff);
}
.upload-box img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.upload-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--muted, #8a90a6);
}
</style>
