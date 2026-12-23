<template>
  <div class="app-shell">
    <!-- 登录态检测骨架屏 -->
    <div
      v-if="authChecking"
      style="min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 24px"
    >
      <div class="glass-strong" style="padding: 28px 36px; text-align: center; max-width: 380px; width: 100%">
        <div class="brand-icon" style="margin: 0 auto 14px">
          <el-icon :size="20"><Grid /></el-icon>
        </div>
        <div style="font-weight: 700; font-size: 16px; margin-bottom: 6px">Image to Excel Studio</div>
        <div class="glass-muted" style="font-size: 13px">正在校验访问权限...</div>
      </div>
    </div>

    <!-- 全站登录门禁（未登录时拦截访问，防止他人盗刷额度与对象存储） -->
    <div
      v-else-if="authRequired && !authenticated"
      style="min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 24px"
    >
      <div class="glass-strong" style="padding: 34px 32px; max-width: 420px; width: 100%">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 20px">
          <div style="display: flex; align-items: center; gap: 10px">
            <span class="brand-icon">
              <el-icon :size="18"><Lock /></el-icon>
            </span>
            <div>
              <div style="font-weight: 800; font-size: 17px">Image to Excel Studio</div>
              <div class="glass-muted" style="font-size: 12px">私有报价单 AI 提取工作台</div>
            </div>
          </div>
          <el-select v-model="theme" size="small" style="width: 112px" aria-label="切换主题">
            <el-option label="🌸 霞光" value="aurora" />
            <el-option label="🌌 星云" value="nebula" />
            <el-option label="🏛️ 杂志" value="editorial" />
          </el-select>
        </div>

        <el-alert
          v-if="!authConfigured"
          type="warning"
          show-icon
          :closable="false"
          title="服务端尚未配置 AUTH_USERNAME / AUTH_PASSWORD"
          description="请在 Vercel 项目环境变量中配置登录账号与密码后重新部署。"
          style="margin-bottom: 16px"
        />

        <el-alert
          v-if="loginError"
          type="error"
          show-icon
          :closable="false"
          :title="loginError"
          style="margin-bottom: 16px"
        />

        <form style="display: flex; flex-direction: column; gap: 14px" @submit.prevent="handleLogin">
          <div>
            <label style="display: block; font-size: 13px; font-weight: 600; margin-bottom: 6px">账号</label>
            <el-input
              v-model="loginUsername"
              size="large"
              placeholder="请输入管理员用户名"
              autocomplete="username"
              clearable
            />
          </div>

          <div>
            <label style="display: block; font-size: 13px; font-weight: 600; margin-bottom: 6px">密码</label>
            <el-input
              v-model="loginPassword"
              type="password"
              size="large"
              show-password
              placeholder="请输入登录密码"
              autocomplete="current-password"
              @keyup.enter="handleLogin"
            />
          </div>

          <el-button
            type="primary"
            size="large"
            native-type="submit"
            :loading="loggingIn"
            :disabled="!loginUsername.trim() || !loginPassword"
            style="width: 100%; margin-top: 6px"
          >
            {{ loggingIn ? "正在验证..." : "登录工作台" }}
          </el-button>
        </form>

        <div class="glass-muted" style="font-size: 12px; text-align: center; margin-top: 16px; line-height: 1.6">
          登录成功后当前浏览器将保持 7 天免密状态，可随时在右上角退出登录。
        </div>
      </div>
    </div>

    <!-- 已认证主工作台 -->
    <template v-else>
    <!-- 顶部毛玻璃导航栏 -->
    <header class="glass-strong top-nav">
      <div class="brand-mark" @click="activeTab = 'workspace'">
        <span class="brand-icon">
          <el-icon :size="18"><Grid /></el-icon>
        </span>
        <span>Image to Excel Studio</span>
      </div>

      <nav class="nav-pills" aria-label="主导航">
        <button
          type="button"
          class="nav-pill-btn"
          :class="{ 'is-active': activeTab === 'workspace' }"
          @click="activeTab = 'workspace'"
        >
          工作台
        </button>
        <button
          type="button"
          class="nav-pill-btn"
          :class="{ 'is-active': activeTab === 'guide' }"
          @click="activeTab = 'guide'"
        >
          使用指南
        </button>
        <button
          type="button"
          class="nav-pill-btn"
          :class="{ 'is-active': activeTab === 'history' }"
          @click="openHistoryTab"
        >
          转换记录
        </button>
        <button
          type="button"
          class="nav-pill-btn"
          :class="{ 'is-active': activeTab === 'faq' }"
          @click="activeTab = 'faq'"
        >
          FAQ
        </button>
        <button
          type="button"
          class="nav-pill-btn"
          title="查看或批量维护云端「机型 ↔ 网络型号」记忆库（零 AI Token 自动消歧）"
          @click="modelDictDialogVisible = true"
        >
          机型字典<template v-if="modelDictCount > 0"> ({{ modelDictCount }})</template>
        </button>
      </nav>

      <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
        <span class="gem-pill" :class="geminiConfigured ? 'pill-emerald' : 'pill-gold'">
          {{ geminiConfigured ? activeModel : "演示模式" }}
        </span>
        <span v-if="b2Configured" class="gem-pill pill-sky">B2 云存档</span>

        <el-select v-model="theme" size="small" style="width: 112px" aria-label="切换主题">
          <el-option label="🌸 霞光" value="aurora" />
          <el-option label="🌌 星云" value="nebula" />
          <el-option label="🏛️ 杂志" value="editorial" />
        </el-select>

        <el-button size="small" @click="paletteVisible = true">⌘K</el-button>

        <template v-if="authRequired">
          <span class="gem-pill pill-violet">{{ currentUsername || "admin" }}</span>
          <el-button size="small" type="danger" plain @click="handleLogout">退出</el-button>
        </template>
      </div>
    </header>

    <main class="main-container">
      <!-- ==================== 工作台主视图 ==================== -->
      <template v-if="activeTab === 'workspace'">
        <section class="hero-section" style="padding: 16px 0 18px">
          <h1 class="hero-title" style="font-size: clamp(1.45rem, 2.6vw, 2rem); margin-bottom: 6px">
            图片智能转 Excel 工作台
          </h1>
          <p class="hero-subtitle" style="margin-bottom: 14px">
            支持手机/平板超长报价单、财务报表、发票明细与各类办公表格，智能找缝切片并自动归档至 Backblaze B2。
          </p>

          <div class="mode-switch-wrap" role="tablist" aria-label="转换模式">
            <button
              type="button"
              class="mode-tab"
              :class="{ 'is-active': mode === 'excel' }"
              @click="mode = 'excel'"
            >
              Image to Excel
            </button>
            <button
              type="button"
              class="mode-tab"
              :class="{ 'is-active': mode === 'text' }"
              @click="mode = 'text'"
            >
              Image to Text
            </button>
          </div>
        </section>

        <!-- 多设备并发运行提示横幅（检测到另一台电脑正在跑任务时友好提醒） -->
        <el-alert
          v-if="otherActiveJobs.length > 0 && !extracting"
          type="warning"
          show-icon
          :closable="false"
          style="margin-bottom: 16px; border-radius: var(--glass-radius-sm)"
        >
          <template #title>
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap">
              <span>
                检测到另一台设备正在处理「{{ otherActiveJobs[0].title }}」（当前进度
                <strong>{{ otherActiveJobs[0].completed_items }}/{{ otherActiveJobs[0].total_items }}</strong>，已运行
                {{ formatElapsed(otherActiveJobs[0].elapsed_seconds) }}），为避免触发 API 并发限流，建议稍等片刻再开始。
              </span>
              <el-button size="small" plain type="warning" @click="checkOtherActiveJobs">刷新状态</el-button>
            </div>
          </template>
        </el-alert>

        <!-- 断点续传恢复横幅（意外中断、浏览器休眠被杀或上次手动暂停后，下次打开一键接着跑剩余图片） -->
        <el-alert
          v-if="pendingCheckpoint && pendingCheckpointSummary.remaining > 0 && !extracting"
          type="info"
          show-icon
          :closable="false"
          style="margin-bottom: 16px; border-radius: var(--glass-radius-sm)"
        >
          <template #title>
            <div style="display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap">
              <span>
                检测到未完成的断点任务「<strong>{{ pendingCheckpoint.title }}</strong>」：已完成
                <strong>{{ pendingCheckpointSummary.completed }}/{{ pendingCheckpointSummary.total }}</strong> 份，剩余
                <strong>{{ pendingCheckpointSummary.remaining }}</strong> 份<template v-if="pendingCheckpointSummary.cachedSliceCount > 0">（已缓存 {{ pendingCheckpointSummary.cachedSliceCount }} 段切片进度）</template>·
                {{ pendingCheckpoint.stoppedByUser ? "上次已手动停止" : "上次意外中断/休眠" }}，续跑将直接合并进同一个压缩包。
              </span>
              <div style="display: flex; gap: 8px; flex-wrap: wrap">
                <el-button size="small" type="primary" @click="resumeFromCheckpoint">
                  继续接着跑剩余 {{ pendingCheckpointSummary.remaining }} 份
                </el-button>
                <el-button size="small" type="danger" plain @click="discardCheckpoint">丢弃断点</el-button>
              </div>
            </div>
          </template>
        </el-alert>

        <!-- 双栏队列式上传工作台 -->
        <section ref="uploaderAnchorRef" class="glass-strong uploader-shell">
          <div class="uploader-grid">
            <!-- 左栏：拖拽 / 粘贴 / 浏览 -->
            <div
              class="dropzone-box"
              :class="{ 'is-dragover': isDragging }"
              tabindex="0"
              role="button"
              aria-label="拖拽、粘贴或点击选择表格图片"
              @click="fileInputRef?.click()"
              @keydown.enter.prevent="fileInputRef?.click()"
              @dragover.prevent="isDragging = true"
              @dragleave.prevent="isDragging = false"
              @drop.prevent="onDropFiles"
            >
              <input
                ref="fileInputRef"
                type="file"
                multiple
                accept="image/*,.heic,.heif,.jfif"
                style="display: none"
                @change="onFileSelect"
              />
              <el-icon :size="44" style="color: var(--glass-accent)">
                <UploadFilled />
              </el-icon>
              <div style="font-weight: 700; font-size: 16px; color: var(--glass-text)">
                拖拽表格图片到此处、点击浏览，或 <kbd>Ctrl+V</kbd> 粘贴截图
              </div>
              <div class="glass-muted" style="font-size: 13px">
                支持 JPG, PNG, WEBP, GIF, HEIC · 单张上限 10MB · 单批最多 20 张长图
              </div>
              <div style="display: flex; gap: 10px; justify-content: center; margin-top: 6px" @click.stop>
                <el-button type="primary" @click="fileInputRef?.click()">选择图片文件</el-button>
              </div>
            </div>

            <!-- 右栏：待转换队列 + 核心参数 + 自定义额度 + 转换按钮 -->
            <div class="queue-panel">
              <div>
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px">
                  <span style="font-weight: 700; font-size: 14px">
                    待处理队列 (<span class="num-tabular">{{ queue.length }}</span>/20)
                  </span>
                  <span v-if="!geminiConfigured" class="gem-pill pill-gold">未配置 Key · 演示模式</span>
                </div>

                <div
                  v-if="queue.length === 0"
                  class="glass-muted"
                  style="
                    padding: 26px 12px;
                    text-align: center;
                    font-size: 13px;
                    border: 1px dashed var(--glass-border);
                    border-radius: var(--glass-radius-sm);
                  "
                >
                  暂无图片。可一次选中多张报价单，或直接 <kbd>Ctrl+V</kbd> 连续粘贴多张截图。
                </div>

                <div
                  v-else
                  v-auto-animate
                  style="display: flex; flex-direction: column; gap: 8px; max-height: 205px; overflow: auto"
                >
                  <div v-for="(item, idx) in queue" :key="item.id" class="queue-item">
                    <div style="display: flex; align-items: center; gap: 10px; min-width: 0">
                      <img :src="item.previewUrl" :alt="item.file.name" class="queue-thumb" />
                      <div style="min-width: 0">
                        <div
                          style="
                            font-weight: 600;
                            font-size: 13px;
                            white-space: nowrap;
                            overflow: hidden;
                            text-overflow: ellipsis;
                          "
                        >
                          {{ item.file.name }}
                        </div>
                        <div class="glass-muted num-tabular" style="font-size: 12px">
                          {{ formatSize(item.file.size) }}
                        </div>
                      </div>
                    </div>

                    <div style="display: flex; align-items: center; gap: 4px; flex-shrink: 0">
                      <el-button
                        size="small"
                        text
                        :disabled="extracting || rotatingQueueId === item.id"
                        title="顺时针旋转 90°（纠正横拍单据）"
                        @click="rotateQueueItem(idx)"
                      >
                        ↻ 90°
                      </el-button>
                      <el-button v-if="idx > 0" size="small" text @click="moveQueueItem(idx, -1)">↑</el-button>
                      <el-button
                        v-if="idx < queue.length - 1"
                        size="small"
                        text
                        @click="moveQueueItem(idx, 1)"
                      >
                        ↓
                      </el-button>
                      <el-button size="small" text type="danger" @click="removeQueueItem(idx)">×</el-button>
                    </div>
                  </div>
                </div>
              </div>

              <div style="display: flex; flex-direction: column; gap: 10px; margin-top: 10px">
                <!-- 高频核心参数直出 -->
                <div
                  class="glass"
                  style="padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; border-radius: var(--glass-radius-sm)"
                >
                  <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px">
                    <span style="font-size: 12.5px; font-weight: 600">场景识别：</span>
                    <el-radio-group v-model="docType" size="small">
                      <el-radio value="auto">✨ 智能自动</el-radio>
                      <el-radio value="quotation">📱 报价单</el-radio>
                      <el-radio value="general">📊 通用表</el-radio>
                    </el-radio-group>
                  </div>

                  <div
                    v-if="docType !== 'general'"
                    style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px"
                  >
                    <span style="font-size: 12.5px; font-weight: 600">右侧备注列：</span>
                    <el-switch
                      v-model="pricesOnly"
                      active-text="仅提机型+价格"
                      inactive-text="完整保留"
                    />
                  </div>

                  <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px">
                    <span style="font-size: 12.5px; font-weight: 600">双模型交叉核验：</span>
                    <el-switch
                      v-model="dualVerify"
                      active-text="开启(分歧留空标黄)"
                      inactive-text="单模型"
                    />
                  </div>

                  <div
                    v-if="dualVerify"
                    style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px"
                    title="仅在双模型分歧且云端字典解不了（如机型+入网号双空、内存/容量分歧）时，自动调用免费 Gemini 4 Hydrogen 看图裁决；免费额度用完自动静默跳过"
                  >
                    <span style="font-size: 12.5px; font-weight: 600">旗舰复核歧义格：</span>
                    <el-switch
                      v-model="hydrogenJudge"
                      active-text="Hydrogen自动裁决"
                      inactive-text="关闭"
                    />
                  </div>
                </div>

                <!-- 低频高级选项折叠区 -->
                <div
                  class="glass"
                  style="padding: 8px 12px; border-radius: var(--glass-radius-sm)"
                >
                  <button
                    type="button"
                    style="
                      width: 100%;
                      display: flex;
                      align-items: center;
                      justify-content: space-between;
                      background: transparent;
                      border: none;
                      padding: 2px 0;
                      cursor: pointer;
                      color: var(--glass-text);
                      font-size: 12.5px;
                      font-weight: 600;
                    "
                    @click="showAdvancedOptions = !showAdvancedOptions"
                  >
                    <span>高级选项</span>
                    <span class="glass-muted" style="font-weight: 400; font-size: 12px">
                      {{ modelTier === "fast" ? "Flash Lite" : "Hydrogen" }} ·
                      {{ mergePerImage ? "单图合表" : "保留子表" }} ·
                      {{ showAdvancedOptions ? "收起 ▲" : "展开 ▼" }}
                    </span>
                  </button>

                  <div
                    v-if="showAdvancedOptions"
                    style="display: flex; flex-direction: column; gap: 9px; margin-top: 10px; padding-top: 9px; border-top: 1px solid var(--glass-border)"
                  >
                    <el-input
                      v-model="customHint"
                      size="small"
                      clearable
                      placeholder="可选提示词（如：保留前导零、备注放提示栏）"
                    />
                    <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px">
                      <span style="font-size: 12px; font-weight: 600">单图多表处理：</span>
                      <el-switch
                        v-model="mergePerImage"
                        active-text="合为1个Sheet"
                        inactive-text="保留多子表"
                      />
                    </div>
                    <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px">
                      <span style="font-size: 12px; font-weight: 600">识别模型档位：</span>
                      <el-radio-group v-model="modelTier" size="small">
                        <el-radio value="fast">极速稳定</el-radio>
                        <el-radio value="accurate">旗舰精读</el-radio>
                      </el-radio-group>
                    </div>
                    <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px">
                      <span style="font-size: 12px; font-weight: 600">多图默认打包：</span>
                      <el-radio-group v-model="outputMode" size="small">
                        <el-radio value="per_image">一图一表 (.zip)</el-radio>
                        <el-radio value="all_in_one">合并多 Sheet</el-radio>
                      </el-radio-group>
                    </div>
                  </div>
                </div>

                <!-- 自定义每日额度条 -->
                <div
                  class="gem-pill pill-sky"
                  style="justify-content: space-between; padding: 6px 10px 6px 12px; border-radius: var(--glass-radius-sm)"
                >
                  <span style="font-size: 12.5px">今日剩余免费额度</span>
                  <div style="display: flex; align-items: center; gap: 8px">
                    <span class="num-tabular" style="font-weight: 700">
                      {{ quotaUnlimited ? `不限次（已用 ${quotaUsed}）` : `${quotaRemaining} / ${quotaLimit} 次` }}
                    </span>
                    <el-button size="small" text type="primary" style="padding: 2px 6px; height: auto" @click="openQuotaDialog">
                      设置
                    </el-button>
                  </div>
                </div>

                <div style="display: flex; gap: 10px">
                  <el-button :disabled="queue.length === 0 || extracting" @click="clearQueue">
                    清空队列
                  </el-button>
                  <el-button
                    type="primary"
                    style="flex: 1"
                    :loading="extracting"
                    :disabled="queue.length === 0"
                    @click="startBatchExtraction"
                  >
                    {{ extracting ? `正在后台分片处理 (${doneCount}/${progressItems.length})...` : "开始提取并归档" }}
                  </el-button>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- 最近一批原图本地缓存条（仅保留最近 1 批，0 云端占用，支持整批装回队列或一键释放） -->
        <section
          v-if="recentBatchArchive && !pendingCheckpoint && !extracting"
          class="glass"
          style="
            padding: 12px 16px;
            margin-bottom: 18px;
            border-radius: var(--glass-radius-sm);
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            flex-wrap: wrap;
          "
        >
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap; min-width: 0">
            <span class="gem-pill pill-violet">本地原图缓存 · 仅留最近 1 批</span>
            <span style="font-size: 13px; color: var(--glass-text)">
              「<strong>{{ recentBatchArchive.title }}</strong>」共
              <strong class="num-tabular">{{ recentBatchArchive.files.length }}</strong> 张 · 约
              <strong class="num-tabular">{{ formatSize(recentBatchArchive.totalBytes) }}</strong>
            </span>
            <span class="glass-muted" style="font-size: 12px">
              0 云端占用，新一批开跑自动替换；支持下方点单张「重跑此图」或整批装回队列
            </span>
          </div>
          <div style="display: flex; align-items: center; gap: 8px; flex-shrink: 0; flex-wrap: wrap">
            <el-button size="small" type="primary" plain @click="reloadRecentBatchToQueue">
              全部装回队列 ({{ recentBatchArchive.files.length }})
            </el-button>
            <el-button size="small" type="danger" plain @click="confirmClearRecentArchive">
              释放本地缓存
            </el-button>
          </div>
        </section>

        <!-- 实时批处理进度条面板（多张报价单时无需干等，可查看每张进度、防休眠状态与断点操作） -->
        <section v-if="progressItems.length > 0" class="glass-strong" style="padding: 18px 20px; margin-bottom: 22px">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; flex-wrap: wrap; gap: 8px">
            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
              <span style="font-weight: 700; font-size: 15px">批处理任务进度</span>
              <span
                class="gem-pill"
                :class="
                  networkPaused
                    ? 'pill-gold'
                    : extracting
                    ? 'pill-sky'
                    : (failedCount > 0 || (stoppedByUser && unfinishedCount > 0))
                    ? 'pill-gold'
                    : 'pill-emerald'
                "
              >
                {{
                  networkPaused
                    ? `网络已断开 · 自动暂停等待重连 (${networkPausedSec}s)`
                    : autoRescuing
                    ? `自动补跑偶发失败项 (${completedCount} / ${progressItems.length})`
                    : extracting
                    ? `处理中 ${doneCount} / ${progressItems.length} · 防休眠保活中`
                    : stoppedByUser && unfinishedCount > 0
                    ? `已手动停止 · 完成 ${completedCount} / ${progressItems.length}`
                    : failedCount > 0
                    ? `已完成 ${completedCount} / ${progressItems.length}（${failedCount} 份失败）`
                    : `全部完成 ${completedCount} / ${progressItems.length}`
                }}
              </span>
            </div>
            <div style="display: flex; gap: 8px; flex-wrap: wrap">
              <el-button
                v-if="extracting"
                size="small"
                type="danger"
                plain
                :disabled="stopRequested"
                @click="stopCurrentBatch"
              >
                {{ stopRequested ? "正在停止..." : "停止任务" }}
              </el-button>
              <el-button
                v-if="!extracting && stoppedByUser && unfinishedCount > 0 && lastBatchJobUid && lastBatchSnapshot.length > 0"
                size="small"
                type="primary"
                @click="resumeFromCheckpoint"
              >
                继续接着跑剩余 {{ unfinishedCount }} 份
              </el-button>
              <el-button
                v-if="!extracting && !stoppedByUser && failedCount > 0 && lastBatchJobUid && lastBatchSnapshot.length > 0"
                size="small"
                type="warning"
                @click="retryFailedItems"
              >
                仅重试失败图片 ({{ failedCount }} 份)
              </el-button>
              <el-button
                v-if="!extracting && (stoppedByUser || failedCount > 0) && pendingCheckpoint"
                size="small"
                type="danger"
                plain
                @click="discardCheckpoint"
              >
                彻底作废清空断点
              </el-button>
              <el-button v-if="!extracting && lastBatchJobUid && completedCount > 0" size="small" type="primary" plain @click="downloadLastJobPackage">
                从 B2 下载本批成品
              </el-button>
              <el-button v-if="!extracting" size="small" text @click="progressItems = []">收起进度</el-button>
            </div>
          </div>

          <div v-if="extracting" class="glass-muted" style="font-size: 12px; margin-bottom: 10px; line-height: 1.5">
            已启用后台抗降频计时器、防休眠锁与断网自动暂停续跑；切片进度实时落盘，即使浏览器标签页休眠或意外关闭，下次打开也可一键从断点接着跑（若长期切后台运行，建议在浏览器设置中将本域名加入「永不休眠站点」）。
          </div>

          <el-progress
            :percentage="progressPercent"
            :status="extracting ? undefined : (failedCount > 0 ? 'warning' : 'success')"
            :stroke-width="10"
            style="margin-bottom: 12px"
          />

          <div v-auto-animate style="display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px">
            <div v-for="(pItem, pIdx) in progressItems" :key="pItem.id" class="queue-item">
              <div style="min-width: 0; flex: 1">
                <div style="font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
                  {{ pItem.quoteTitle || pItem.filename }}
                </div>
                <div class="glass-muted" style="font-size: 12px">
                  {{ pItem.message }}
                </div>
              </div>
              <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0">
                <el-button
                  v-if="!extracting && canRerunProgressItem(pIdx)"
                  size="small"
                  type="warning"
                  plain
                  title="用当前工作台参数重新识别此图并原位更新结果"
                  @click="rerunSingleImage({ itemIndex: pIdx })"
                >
                  重跑此图
                </el-button>
                <span
                  class="gem-pill"
                  :class="
                    pItem.status === 'completed'
                      ? 'pill-emerald'
                      : pItem.status === 'processing'
                      ? 'pill-sky'
                      : pItem.status === 'failed'
                      ? 'pill-coral'
                      : 'pill-gold'
                  "
                >
                  {{
                    pItem.status === "completed"
                      ? "已完成"
                      : pItem.status === "processing"
                      ? "识别中"
                      : pItem.status === "failed"
                      ? "失败"
                      : "排队中"
                  }}
                </span>
              </div>
            </div>
          </div>
        </section>

        <!-- 分栏交互式编辑器 -->
        <div ref="editorAnchorRef">
          <TableEditorPanel
            v-if="quotations.length > 0"
            v-model:quotations="quotations"
            v-model:merge-per-image="mergePerImage"
            :preview-map="previewMap"
            :mode="mode"
            :can-rerun-map="editorCanRerunMap"
            :rerunning-quote-idx="rerunningQuoteIdx"
            :rejudging-quote-idx="rejudgingQuoteIdx"
            :extracting="extracting"
            @clear-draft="clearDraft"
            @dict-updated="(total: number) => (modelDictCount = total)"
            @rerun-quotation="handleRerunFromEditor"
            @rejudge-warnings="handleRejudgeWarningsFromEditor"
          />
        </div>
      </template>

      <!-- ==================== 使用指南视图 ==================== -->
      <section v-else-if="activeTab === 'guide'" class="glass-strong" style="padding: 24px">
        <h2 class="section-heading">4 步高效完成图片转 Excel</h2>
        <p class="section-sub">兼容手机/平板超长报价单与财务/发票/库存等通用表格，自动切片识别并归档至 Backblaze B2。</p>
        <div class="bento-grid">
          <SpotlightCard v-for="(step, idx) in guideSteps" :key="step.title">
            <span class="gem-pill pill-violet" style="margin-bottom: 10px">STEP 0{{ idx + 1 }}</span>
            <div style="font-weight: 700; font-size: 15.5px; margin-bottom: 6px">{{ step.title }}</div>
            <p class="glass-muted" style="margin: 0; font-size: 13.5px; line-height: 1.65">{{ step.desc }}</p>
          </SpotlightCard>
        </div>
        <div style="margin-top: 12px">
          <el-button type="primary" @click="activeTab = 'workspace'">返回工作台开始批量处理</el-button>
        </div>
      </section>

      <!-- ==================== 转换记录视图（含 Backblaze B2 云端批次存档下载 + 一键清空释放空间） ==================== -->
      <section v-else-if="activeTab === 'history'" style="display: flex; flex-direction: column; gap: 18px">
        <div class="glass-strong" style="padding: 22px">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; flex-wrap: wrap; gap: 10px">
            <div>
              <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 4px">
                <h2 class="section-heading" style="margin: 0">批量任务与 Backblaze 对象存储存档</h2>
                <span v-if="storageStats" class="gem-pill pill-sky num-tabular">
                  {{ storageStats.backend === "b2" ? "B2 存储桶" : "本地缓存" }}：{{ storageStats.file_count }} 个版本 ·
                  {{ formatSize(storageStats.total_bytes) }}
                </span>
              </div>
              <p class="section-sub" style="margin-bottom: 0">
                每次处理完的独立报价单 <code>.xlsx</code>、多图汇总 <code>.zip</code> 与结构化数据均持久化至 Backblaze B2；删除或一键清空将同步彻底清理云端文件及历史版本，释放 10GB 免费额度。
              </p>
            </div>
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <el-button size="small" :loading="loadingHistory" @click="loadHistory">刷新记录</el-button>
              <el-button
                size="small"
                type="warning"
                plain
                :loading="purgingB2"
                @click="confirmPurgeB2"
              >
                一键释放 B2 空间
              </el-button>
              <el-button
                size="small"
                type="danger"
                :loading="clearingAll"
                :disabled="batchJobs.length === 0 && historyList.length === 0 && (storageStats?.file_count ?? 0) === 0"
                @click="confirmClearAllRecords"
              >
                一键清空全部记录
              </el-button>
            </div>
          </div>

          <el-empty v-if="batchJobs.length === 0" description="暂无批次任务记录，去工作台上传报价单试试吧" :image-size="72" />

          <div v-else v-auto-animate style="display: flex; flex-direction: column; gap: 14px">
            <div v-for="job in batchJobs" :key="job.job_uid" class="glass" style="padding: 16px">
              <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 10px">
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                  <span style="font-weight: 700; font-size: 15px">{{ job.title }}</span>
                  <span class="gem-pill" :class="job.storage_backend === 'b2' ? 'pill-sky' : 'pill-gold'">
                    {{ job.storage_backend === "b2" ? "Backblaze B2" : "本地缓存" }}
                  </span>
                  <span class="gem-pill" :class="job.status === 'completed' ? 'pill-emerald' : job.status === 'running' ? 'pill-sky' : 'pill-gold'">
                    {{ job.completed_items }}/{{ job.total_items }} 份 · {{ formatJobStatus(job.status) }}
                  </span>
                  <span class="glass-muted num-tabular" style="font-size: 12px">{{ formatBeijingTime(job.created_at) }}</span>
                </div>

                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                  <el-button
                    v-if="latestLocalImageBatch && latestLocalImageBatch.jobUid === job.job_uid"
                    size="small"
                    type="warning"
                    plain
                    :disabled="extracting"
                    title="该批次的原图仍缓存在本地浏览器中，可一键装回工作台队列增删或调整参数后重跑"
                    @click="reloadRecentBatchToQueue"
                  >
                    装回队列重跑
                  </el-button>
                  <el-button
                    v-if="job.json_b2_key"
                    size="small"
                    :loading="loadingJobUid === job.job_uid"
                    @click="restoreJobToEditor(job.job_uid)"
                  >
                    载入工作台编辑
                  </el-button>
                  <el-button
                    v-if="hasJobZipDownload(job) || (job.items.length === 1 && job.items[0]?.xlsx_b2_key)"
                    size="small"
                    type="primary"
                    :loading="downloadingKey === job.job_uid"
                    @click="
                      downloadStoredArtifact(
                        job.job_uid,
                        undefined,
                        hasJobZipDownload(job)
                          ? job.zip_filename || `${job.title}_打包.zip`
                          : job.items[0]?.xlsx_filename || '表格.xlsx'
                      )
                    "
                  >
                    {{
                      hasJobZipDownload(job)
                        ? `一键打包下载 (.zip · ${job.completed_xlsx_count || job.completed_items}份)`
                        : "下载表格 (.xlsx)"
                    }}
                  </el-button>
                  <el-button size="small" type="danger" text @click="removeBatchJob(job.job_uid)">删除并释放</el-button>
                </div>
              </div>

              <!-- 批次内每张表格明细 -->
              <div v-if="job.items.length > 0" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr)); gap: 8px">
                <div v-for="item in job.items" :key="item.id" class="queue-item">
                  <div style="min-width: 0; flex: 1">
                    <div style="font-weight: 600; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
                      {{ item.quote_title || item.source_filename }}
                    </div>
                    <div
                      class="glass-muted num-tabular"
                      style="font-size: 12px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis"
                    >
                      {{ item.row_count }}×{{ item.col_count }} · {{ item.engine }}
                    </div>
                  </div>
                  <el-button
                    v-if="item.status === 'completed' && item.xlsx_b2_key"
                    size="small"
                    plain
                    style="flex-shrink: 0"
                    :loading="downloadingKey === `${job.job_uid}-${item.id}`"
                    @click="downloadStoredArtifact(job.job_uid, item.id, item.xlsx_filename)"
                  >
                    下载 .xlsx
                  </el-button>
                  <span v-else-if="item.status === 'completed'" class="gem-pill pill-gold">云端已清理</span>
                  <span v-else class="gem-pill pill-coral">失败</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 单文件调用流水表 -->
        <div class="glass-strong" style="padding: 22px">
          <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; flex-wrap: wrap; gap: 8px">
            <h3 class="section-heading" style="font-size: 1.15rem; margin: 0">单张识别调用明细</h3>
            <span class="glass-muted" style="font-size: 12.5px">共 {{ historyList.length }} 条记录（点击上方「一键清空全部记录」可一并删除）</span>
          </div>
          <el-table :data="historyList" stripe style="width: 100%" empty-text="暂无转换记录">
            <el-table-column prop="id" label="ID" width="70" />
            <el-table-column prop="filename" label="源图片文件名" min-width="200" />
            <el-table-column label="文件大小" width="110">
              <template #default="{ row }">
                <span class="num-tabular">{{ formatSize(row.file_size_bytes) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="提取规模" width="140">
              <template #default="{ row }">
                <span class="num-tabular">{{ row.sheet_count }} 表 · {{ row.row_count }}×{{ row.col_count }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="engine" label="识别引擎" width="160" />
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <span class="gem-pill" :class="row.status === 'demo' ? 'pill-gold' : 'pill-emerald'">
                  {{ row.status === "demo" ? "演示" : "成功" }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="时间 (北京时间)" width="175">
              <template #default="{ row }">
                <span class="num-tabular">{{ formatBeijingTime(row.created_at) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="80">
              <template #default="{ row }">
                <el-button size="small" type="danger" text @click="removeHistory(row.id)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>

      <!-- ==================== FAQ 视图 ==================== -->
      <section v-else class="glass-strong" style="padding: 24px">
        <h2 class="section-heading">常见问题 (FAQ)</h2>
        <p class="section-sub">关于报价单合表、长图保真、Backblaze B2 云端下载的常见问题。</p>
        <div class="bento-grid">
          <SpotlightCard v-for="(faq, idx) in faqs" :key="faq.q">
            <span class="gem-pill pill-sky num-tabular" style="margin-bottom: 8px">Q{{ idx + 1 }}</span>
            <div style="font-weight: 700; font-size: 15px; margin-bottom: 6px">{{ faq.q }}</div>
            <p class="glass-muted" style="margin: 0; font-size: 13.5px; line-height: 1.65">{{ faq.a }}</p>
          </SpotlightCard>
        </div>
      </section>
    </main>

    <footer
      class="glass-muted"
      style="text-align: center; padding: 18px 16px 28px; font-size: 13px; border-top: 1px solid var(--glass-border)"
    >
      Image to Excel Studio · Vue 3 + FastAPI + Gemini Vision + Backblaze B2 + openpyxl
    </footer>

    <CommandPalette v-model:visible="paletteVisible" :commands="commandItems" />

    <ModelDictDialog
      v-model:visible="modelDictDialogVisible"
      @count-changed="(total: number) => (modelDictCount = total)"
    />

    <!-- 自定义每日额度设置弹窗 -->
    <el-dialog
      v-model="quotaDialogVisible"
      title="自定义每日免费额度"
      width="420px"
      align-center
      destroy-on-close
    >
      <div style="display: flex; flex-direction: column; gap: 16px">
        <div
          class="glass"
          style="padding: 10px 14px; display: flex; align-items: center; justify-content: space-between; border-radius: var(--glass-radius-sm)"
        >
          <span style="font-size: 13px">今日已使用次数</span>
          <div style="display: flex; align-items: center; gap: 10px">
            <span class="num-tabular" style="font-weight: 700; font-size: 15px">{{ quotaUsed }} 次</span>
            <el-button
              size="small"
              type="warning"
              plain
              :disabled="quotaUsed === 0 || savingQuota"
              @click="handleResetQuotaUsed"
            >
              重置今日已用
            </el-button>
          </div>
        </div>

        <div style="display: flex; align-items: center; justify-content: space-between">
          <div>
            <div style="font-weight: 600; font-size: 13.5px">不限次模式</div>
            <div class="glass-muted" style="font-size: 12px">开启后关闭每日上限校验，适合大批量集中处理</div>
          </div>
          <el-switch v-model="quotaFormUnlimited" />
        </div>

        <div v-if="!quotaFormUnlimited" style="display: flex; flex-direction: column; gap: 10px">
          <div style="display: flex; align-items: center; justify-content: space-between">
            <span style="font-weight: 600; font-size: 13.5px">每日上限次数</span>
            <el-input-number
              v-model="quotaFormLimit"
              :min="1"
              :max="100000"
              :step="50"
              size="default"
              style="width: 170px"
            />
          </div>
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <span class="glass-muted" style="font-size: 12px">快捷设定：</span>
            <el-button
              v-for="preset in [50, 200, 500, 1000]"
              :key="preset"
              size="small"
              :type="quotaFormLimit === preset ? 'primary' : 'default'"
              plain
              @click="quotaFormLimit = preset"
            >
              {{ preset }} 次
            </el-button>
          </div>
        </div>

        <div class="glass-muted" style="font-size: 12px; line-height: 1.5">
          保存后将写入数据库，立即对今日及后续每天持续生效。
        </div>
      </div>

      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px">
          <el-button @click="quotaDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="savingQuota" @click="handleSaveQuotaConfig">
            保存并持久生效
          </el-button>
        </div>
      </template>
    </el-dialog>
    </template>
  </div>
</template>

<script setup lang="ts">
import axios from "axios";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useEventListener, useMagicKeys } from "@vueuse/core";
import { ElMessage, ElMessageBox } from "element-plus";
import { Grid, Lock, UploadFilled } from "@element-plus/icons-vue";

import SpotlightCard from "./components/SpotlightCard.vue";
import CommandPalette, { type CommandItem } from "./components/CommandPalette.vue";
import ModelDictDialog from "./components/ModelDictDialog.vue";
import TableEditorPanel from "./components/TableEditorPanel.vue";
import { useTheme } from "./composables/useTheme";
import { rotateImageFile90, splitLongImageSmart } from "./utils/imageCompressor";
import {
  checkpointEntryToFile,
  clearBatchCheckpoint,
  clearRecentBatchArchive,
  loadBatchCheckpoint,
  loadRecentBatchArchive,
  saveBatchCheckpoint,
  saveRecentBatchArchive,
  summarizeCheckpoint,
  type BatchCheckpointRecord,
  type CheckpointFileEntry,
  type RecentBatchArchive,
  type SliceCheckpoint,
} from "./utils/batchCheckpoint";
import {
  acquireBatchKeepAlive,
  TaskAbortedError,
  waitForNetworkRecovery,
  workerSleep,
  type BatchKeepAliveHandle,
} from "./utils/keepAlive";
import {
  clearAllRecords,
  clearStoredAuthToken,
  commitSlicedQuotation,
  createBatchJob,
  deleteBatchJob,
  deleteHistoryRecord,
  downloadJobArtifact,
  extractApiError,
  extractSlice,
  fetchActiveJobs,
  fetchAuthStatus,
  fetchBatchJobs,
  fetchHealth,
  fetchHistory,
  fetchQuota,
  fetchStorageStats,
  finalizeBatchJob,
  getClientSessionId,
  isNetworkOfflineError,
  isRequestCanceledError,
  judgeSliceConflicts,
  loadJobIntoEditor,
  loginWithPassword,
  processBatchJobItem,
  purgeB2Storage,
  resumeBatchJob,
  sendJobHeartbeat,
  setUnauthorizedHandler,
  updateQuotaConfig,
  type ActiveJobSummary,
  type BatchJob,
  type ConversionRecord,
  type DocScenarioType,
  type QuotationGroup,
  type StorageStats,
} from "./api/convertApi";

interface QueuedImage {
  id: string;
  file: File;
  previewUrl: string;
}

interface ProgressEntry {
  id: string;
  filename: string;
  quoteTitle: string;
  status: "pending" | "processing" | "completed" | "failed";
  message: string;
}

const DRAFT_STORAGE_KEY = "i2e_editor_draft_v2";

const { theme, glass, activeTab } = useTheme();

const mode = ref<"excel" | "text">("excel");
const docType = ref<DocScenarioType>("auto");
const outputMode = ref<"all_in_one" | "per_image">("per_image");
const mergePerImage = ref(true);
const pricesOnly = ref(false);
const dualVerify = ref(true);
const hydrogenJudge = ref(true);
const modelTier = ref<"fast" | "accurate">("fast");
const forceDemo = ref(false);

watch(docType, (val) => {
  if (val === "general") {
    pricesOnly.value = false;
    mergePerImage.value = false;
  } else if (val === "quotation") {
    mergePerImage.value = true;
  }
});
const customHint = ref("");
const showAdvancedOptions = ref(false);
const isDragging = ref(false);
const extracting = ref(false);
const paletteVisible = ref(false);

const fileInputRef = ref<HTMLInputElement | null>(null);
const uploaderAnchorRef = ref<HTMLElement | null>(null);
const editorAnchorRef = ref<HTMLElement | null>(null);

const queue = ref<QueuedImage[]>([]);
const rotatingQueueId = ref<string>("");
const quotations = ref<QuotationGroup[]>([]);
const progressItems = ref<ProgressEntry[]>([]);
const lastBatchJobUid = ref("");
const activeEditorJobUid = ref("");
const lastBatchSnapshot = ref<QueuedImage[]>([]);
const lastBatchCollected = ref<Array<QuotationGroup | null>>([]);

// 断点续传 + 最近一批原图本地缓存 + 手动停止 + 断网自动暂停 + 防休眠保活状态
const pendingCheckpoint = ref<BatchCheckpointRecord | null>(null);
const recentBatchArchive = ref<RecentBatchArchive | null>(null);
const archivePreviewUrls = ref<Record<string, string>>({});
const rerunningQuoteIdx = ref<number | null>(null);
const rejudgingQuoteIdx = ref<number | null>(null);
const stopRequested = ref(false);
const stoppedByUser = ref(false);
const networkPaused = ref(false);
const networkPausedSec = ref(0);
const autoRescuing = ref(false);
let batchAbortController: AbortController | null = null;
let activeKeepAlive: BatchKeepAliveHandle | null = null;
let activeCheckpointRef: BatchCheckpointRecord | null = null;

const geminiConfigured = ref(false);
const geminiKeyCount = ref(1);
const b2Configured = ref(false);
const activeModel = ref("gemini-3.5-flash-lite");
const quotaRemaining = ref(50);
const quotaLimit = ref(50);
const quotaUsed = ref(0);
const quotaUnlimited = ref(false);
const quotaDialogVisible = ref(false);
const quotaFormLimit = ref(50);
const quotaFormUnlimited = ref(false);
const savingQuota = ref(false);
const modelDictDialogVisible = ref(false);
const modelDictCount = ref(0);

// 多设备并发运行检测 + 防误关拦截
const clientSessionId = getClientSessionId();
const otherActiveJobs = ref<ActiveJobSummary[]>([]);
let activeJobsPollTimer: number | null = null;
let heartbeatTimer: number | null = null;

// 登录鉴权状态
const authChecking = ref(true);
const authRequired = ref(false);
const authConfigured = ref(true);
const authenticated = ref(false);
const currentUsername = ref("");
const loginUsername = ref("admin");
const loginPassword = ref("");
const loggingIn = ref(false);
const loginError = ref("");

const batchJobs = ref<BatchJob[]>([]);
const historyList = ref<ConversionRecord[]>([]);
const storageStats = ref<StorageStats | null>(null);
const loadingHistory = ref(false);
const clearingAll = ref(false);
const purgingB2 = ref(false);
const downloadingKey = ref("");
const loadingJobUid = ref("");

const latestLocalImageBatch = computed<{
  kind: "checkpoint" | "archive";
  jobUid: string;
  title: string;
  updatedAt: number;
  totalBytes: number;
  files: CheckpointFileEntry[];
  itemQuoteTitles: string[];
} | null>(() => {
  if (recentBatchArchive.value && recentBatchArchive.value.files.length > 0) {
    const a = recentBatchArchive.value;
    return {
      kind: "archive",
      jobUid: a.jobUid,
      title: a.title,
      updatedAt: a.updatedAt,
      totalBytes: a.totalBytes || a.files.reduce((s, f) => s + (f.size || 0), 0),
      files: a.files,
      itemQuoteTitles: a.itemQuoteTitles || [],
    };
  }
  if (pendingCheckpoint.value && pendingCheckpoint.value.files.length > 0) {
    const c = pendingCheckpoint.value;
    return {
      kind: "checkpoint",
      jobUid: c.jobUid,
      title: c.title,
      updatedAt: c.updatedAt,
      totalBytes: c.files.reduce((s, f) => s + (f.size || 0), 0),
      files: c.files,
      itemQuoteTitles: c.itemQuoteTitles || [],
    };
  }
  return null;
});

const isArchiveMatchingActiveEditor = computed(() => {
  const b = latestLocalImageBatch.value;
  if (!b) return false;
  if (!activeEditorJobUid.value) return true;
  return activeEditorJobUid.value === b.jobUid;
});

function revokeArchivePreviewUrls() {
  for (const url of Object.values(archivePreviewUrls.value)) {
    URL.revokeObjectURL(url);
  }
  archivePreviewUrls.value = {};
}

function rebuildArchivePreviewUrls() {
  revokeArchivePreviewUrls();
  const batch = latestLocalImageBatch.value;
  if (!batch) return;
  const nextMap: Record<string, string> = {};
  for (const entry of batch.files) {
    if (entry.blob && !nextMap[entry.name]) {
      nextMap[entry.name] = URL.createObjectURL(entry.blob);
    }
  }
  archivePreviewUrls.value = nextMap;
}

function resolveQuotationToSourceIndex(quoteIdx: number): number {
  const q = quotations.value[quoteIdx];
  if (!q || !isArchiveMatchingActiveEditor.value) return -1;

  // 1. 优先匹配当前内存中的 lastBatchCollected / lastBatchSnapshot
  if (lastBatchSnapshot.value.length > 0 && (!activeEditorJobUid.value || lastBatchJobUid.value === activeEditorJobUid.value)) {
    const directIdx = lastBatchCollected.value.findIndex((c) => c === q);
    if (directIdx >= 0 && lastBatchSnapshot.value[directIdx]) return directIdx;
    if (
      quoteIdx < lastBatchSnapshot.value.length &&
      lastBatchSnapshot.value[quoteIdx]?.file.name === q.source_filename
    ) {
      return quoteIdx;
    }
    const bySnapName = lastBatchSnapshot.value.findIndex((s) => s.file.name === q.source_filename);
    if (bySnapName >= 0) return bySnapName;
  }

  // 2. 兜底匹配浏览器本地 IndexedDB 中的最近一批原图缓存（刷新/重开浏览器后依然生效）
  const batch = latestLocalImageBatch.value;
  if (!batch) return -1;
  if (quoteIdx < batch.files.length && batch.files[quoteIdx]?.name === q.source_filename) {
    return quoteIdx;
  }
  return batch.files.findIndex((f) => f.name === q.source_filename);
}

const editorCanRerunMap = computed<Record<number, boolean>>(() => {
  const map: Record<number, boolean> = {};
  for (let i = 0; i < quotations.value.length; i++) {
    map[i] = resolveQuotationToSourceIndex(i) >= 0;
  }
  return map;
});

function canRerunProgressItem(itemIdx: number): boolean {
  if (lastBatchSnapshot.value[itemIdx]) return true;
  if (latestLocalImageBatch.value?.files[itemIdx]) return true;
  return false;
}

const previewMap = computed<Record<string, string>>(() => {
  const map: Record<string, string> = {};
  if (!activeEditorJobUid.value || lastBatchJobUid.value === activeEditorJobUid.value) {
    for (const item of lastBatchSnapshot.value) {
      map[item.file.name] = item.previewUrl;
    }
  }
  for (const item of queue.value) {
    map[item.file.name] = item.previewUrl;
  }
  // 本地最近一批原图缓存 URL 独立维护，不受清空待处理队列影响
  if (isArchiveMatchingActiveEditor.value) {
    for (const [fname, url] of Object.entries(archivePreviewUrls.value)) {
      map[fname] = url;
    }
  }
  return map;
});

const completedCount = computed(() => progressItems.value.filter((i) => i.status === "completed").length);
const unfinishedCount = computed(() => progressItems.value.filter((i) => i.status !== "completed").length);
const doneCount = computed(
  () => progressItems.value.filter((i) => i.status === "completed" || i.status === "failed").length
);
const failedCount = computed(() => progressItems.value.filter((i) => i.status === "failed").length);
const pendingCheckpointSummary = computed(() =>
  pendingCheckpoint.value
    ? summarizeCheckpoint(pendingCheckpoint.value)
    : { total: 0, completed: 0, remaining: 0, cachedSliceCount: 0 }
);
const progressPercent = computed(() => {
  if (progressItems.value.length === 0) return 0;
  return Math.round((doneCount.value / progressItems.value.length) * 100);
});

const keys = useMagicKeys();
const cmdK = keys["Meta+K"];
const ctrlK = keys["Ctrl+K"];
watch([cmdK, ctrlK], ([m, c]) => {
  if (m || c) paletteVisible.value = true;
});

useEventListener(window, "beforeunload", (e: BeforeUnloadEvent) => {
  if (extracting.value) {
    e.preventDefault();
    e.returnValue = "批量图片转表格任务正在运行中，刷新或关闭页面将中断未完成的图片，确定离开吗？";
  }
});

useEventListener(document, "visibilitychange", () => {
  if (document.visibilityState === "visible" && (!authRequired.value || authenticated.value)) {
    checkOtherActiveJobs();
  }
});

async function checkOtherActiveJobs() {
  if (authRequired.value && !authenticated.value) return;
  try {
    const res = await fetchActiveJobs(clientSessionId);
    otherActiveJobs.value = res.other_active_jobs || [];
  } catch {
    // 静默忽略轮询偶发波动
  }
}

function formatElapsed(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0));
  if (s < 60) return `${s}秒`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return r > 0 ? `${m}分${r}秒` : `${m}分钟`;
}

function formatJobStatus(status: string): string {
  if (status === "completed") return "已完成";
  if (status === "running") return "运行中";
  if (status === "partial_failed") return "部分完成";
  if (status === "failed") return "失败";
  return status;
}

function hasJobZipDownload(job: BatchJob): boolean {
  if (job.can_download_zip || job.zip_b2_key) return true;
  const xlsxCnt = job.items?.filter((it) => it.status === "completed" && Boolean(it.xlsx_b2_key)).length || 0;
  return xlsxCnt >= 2;
}

function stopHeartbeat() {
  if (heartbeatTimer !== null) {
    window.clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
}

function startActiveJobsPolling() {
  if (activeJobsPollTimer !== null) return;
  checkOtherActiveJobs();
  activeJobsPollTimer = window.setInterval(() => {
    if (document.visibilityState === "visible" && !extracting.value) {
      checkOtherActiveJobs();
    }
  }, 15000);
}

function stopActiveJobsPolling() {
  if (activeJobsPollTimer !== null) {
    window.clearInterval(activeJobsPollTimer);
    activeJobsPollTimer = null;
  }
}

useEventListener(window, "paste", (e: ClipboardEvent) => {
  if (activeTab.value !== "workspace") return;
  const items = e.clipboardData?.items;
  if (!items) return;
  const pastedFiles: File[] = [];
  for (const item of Array.from(items)) {
    if (item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) pastedFiles.push(f);
    }
  }
  if (pastedFiles.length > 0) {
    enqueueFiles(pastedFiles);
    ElMessage.success(`已从剪贴板粘贴 ${pastedFiles.length} 张图片`);
  }
});

watch(
  quotations,
  (val) => {
    if (val.length > 0) {
      try {
        localStorage.setItem(
          DRAFT_STORAGE_KEY,
          JSON.stringify({
            jobUid: activeEditorJobUid.value,
            mergePerImage: mergePerImage.value,
            quotations: val,
          })
        );
      } catch {
        // 忽略容量限制
      }
    } else {
      localStorage.removeItem(DRAFT_STORAGE_KEY);
    }
  },
  { deep: true }
);

function formatSize(bytes: number): string {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatBeijingTime(utcStr?: string): string {
  if (!utcStr) return "-";
  const normalized = utcStr.includes("T") ? utcStr : utcStr.replace(" ", "T");
  const iso = normalized.endsWith("Z") ? normalized : `${normalized}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return utcStr;
  const bj = new Date(d.getTime() + 8 * 3600 * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}:${pad(bj.getUTCSeconds())}`;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function enqueueFiles(files: File[]) {
  const remainingSlots = 20 - queue.value.length;
  if (remainingSlots <= 0) {
    ElMessage.warning("单批最多支持 20 张报价单图片，请先清空或处理当前队列");
    return;
  }
  const accepted = files.slice(0, remainingSlots);
  for (const f of accepted) {
    queue.value.push({
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      file: f,
      previewUrl: URL.createObjectURL(f),
    });
  }
  if (files.length > remainingSlots) {
    ElMessage.warning(`超出单批 20 张限制，已截取前 ${remainingSlots} 张`);
  }
}

function onFileSelect(e: Event) {
  const input = e.target as HTMLInputElement;
  if (input.files?.length) {
    enqueueFiles(Array.from(input.files));
    input.value = "";
  }
}

function onDropFiles(e: DragEvent) {
  isDragging.value = false;
  if (e.dataTransfer?.files?.length) {
    enqueueFiles(Array.from(e.dataTransfer.files));
  }
}

function moveQueueItem(idx: number, delta: number) {
  const target = idx + delta;
  if (target < 0 || target >= queue.value.length) return;
  const arr = [...queue.value];
  [arr[idx], arr[target]] = [arr[target], arr[idx]];
  queue.value = arr;
}

async function rotateQueueItem(idx: number) {
  const target = queue.value[idx];
  if (!target || rotatingQueueId.value) return;
  rotatingQueueId.value = target.id;
  try {
    const rotatedFile = await rotateImageFile90(target.file);
    const nextUrl = URL.createObjectURL(rotatedFile);
    const oldUrl = target.previewUrl;
    const arr = [...queue.value];
    if (arr[idx] && arr[idx].id === target.id) {
      arr[idx] = { ...target, file: rotatedFile, previewUrl: nextUrl };
      queue.value = arr;
      if (!lastBatchSnapshot.value.some((s) => s.previewUrl === oldUrl)) {
        URL.revokeObjectURL(oldUrl);
      }
    } else {
      URL.revokeObjectURL(nextUrl);
    }
  } finally {
    rotatingQueueId.value = "";
  }
}

function removeQueueItem(idx: number) {
  const [removed] = queue.value.splice(idx, 1);
  if (removed && !lastBatchSnapshot.value.some((s) => s.previewUrl === removed.previewUrl)) {
    URL.revokeObjectURL(removed.previewUrl);
  }
}

function clearQueue() {
  const retained = new Set(lastBatchSnapshot.value.map((s) => s.previewUrl));
  for (const item of queue.value) {
    if (!retained.has(item.previewUrl)) {
      URL.revokeObjectURL(item.previewUrl);
    }
  }
  queue.value = [];
}

async function loadSampleImages(sampleNames: string[]) {
  try {
    clearQueue();
    const files: File[] = [];
    for (const sName of sampleNames) {
      const resp = await fetch(`/samples/${sName}`);
      if (!resp.ok) throw new Error(`示例图加载失败：${sName}`);
      const blob = await resp.blob();
      files.push(new File([blob], sName, { type: "image/png" }));
    }
    enqueueFiles(files);
    ElMessage.success(`已添加 ${files.length} 张示例报价单到队列`);
  } catch (err) {
    ElMessage.error(extractApiError(err));
  }
}

function isFatalNonRetryableError(err: unknown): boolean {
  if (!axios.isAxiosError(err)) return false;
  const status = err.response?.status;
  if (status === 400 || status === 401 || status === 403) return true;
  const detail = String(
    (err.response?.data as { detail?: unknown } | undefined)?.detail || ""
  );
  // 1) 本系统每日配额上限 429；2) Google 免费 API 今日总次数(RPD)耗尽 -> 无需白费时间重复重试，直接清晰提示
  if (
    detail.includes("今日额度已达上限") ||
    detail.includes("每日额度") ||
    detail.includes("今日额度(RPD)已耗尽")
  ) {
    return true;
  }
  return false;
}

function isRateLimitRpmError(err: unknown): boolean {
  const msg = extractApiError(err).toLowerCase();
  return msg.includes("rpm") || msg.includes("429") || msg.includes("速率限制") || msg.includes("限流");
}

function summarizeFluctuationReason(err: unknown): string {
  const raw = extractApiError(err);
  const low = raw.toLowerCase();
  if (isRateLimitRpmError(err)) return "触发每分钟限速(429)";
  if (raw.includes("返回空表格") || raw.includes("空表格")) return "模型返回空表格";
  if (raw.includes("截断") || low.includes("incomplete")) return "模型输出截断";
  if (raw.includes("安全策略拦截") || low.includes("safety")) return "触发安全过滤";
  if (low.includes("503") || low.includes("502") || low.includes("504") || raw.includes("拥堵")) return "上游503高峰拥堵";
  if (raw.includes("超时") || low.includes("timeout") || raw.includes("耗时上限")) return "识别响应超时";
  return "网络或模型波动";
}

async function finalizeJobWithRetry(jobUid: string) {
  let lastFinErr: unknown = null;
  for (let attempt = 1; attempt <= 2; attempt++) {
    try {
      await finalizeBatchJob({
        jobUid,
        quotations: [],
        mergePerImage: mergePerImage.value,
        outputMode: outputMode.value,
      });
      return;
    } catch (err) {
      lastFinErr = err;
      if (attempt < 2) {
        await sleep(1200);
      }
    }
  }
  throw lastFinErr;
}

function isNonAutoRescuableErrorMessage(msg: string): boolean {
  const s = String(msg || "");
  return (
    s.includes("今日额度已达上限") ||
    s.includes("每日额度") ||
    s.includes("今日额度(RPD)已耗尽") ||
    s.includes("鉴权失败") ||
    s.includes("不支持的文件格式") ||
    s.includes("超过 10MB")
  );
}

async function refreshPendingCheckpoint() {
  try {
    const cp = await loadBatchCheckpoint();
    if (!cp) {
      pendingCheckpoint.value = null;
      return;
    }
    const summary = summarizeCheckpoint(cp);
    if (summary.remaining <= 0) {
      // 若异常退出前已全部完成，转存为最近一批原图缓存后再清理断点
      const archive: RecentBatchArchive = {
        version: 1,
        jobUid: cp.jobUid,
        title: cp.title,
        createdAt: cp.createdAt,
        updatedAt: Date.now(),
        totalBytes: cp.files.reduce((s, f) => s + (f.size || 0), 0),
        settings: cp.settings,
        files: cp.files,
        itemQuoteTitles: cp.itemQuoteTitles || [],
      };
      await saveRecentBatchArchive(archive);
      recentBatchArchive.value = archive;
      await clearBatchCheckpoint();
      pendingCheckpoint.value = null;
      rebuildArchivePreviewUrls();
      return;
    }
    pendingCheckpoint.value = cp;
    rebuildArchivePreviewUrls();
  } catch {
    pendingCheckpoint.value = null;
  }
}

async function refreshRecentBatchArchive() {
  try {
    recentBatchArchive.value = await loadRecentBatchArchive();
    rebuildArchivePreviewUrls();
  } catch {
    recentBatchArchive.value = null;
  }
}

function buildRecentArchiveFromSnapshot(params: {
  jobUid: string;
  title: string;
  snapshot: QueuedImage[];
  quoteTitles: string[];
  createdAt?: number;
}): RecentBatchArchive {
  const files: CheckpointFileEntry[] = params.snapshot.map((q) => ({
    id: q.id,
    name: q.file.name,
    type: q.file.type || "image/png",
    size: q.file.size,
    blob: q.file,
  }));
  return {
    version: 1,
    jobUid: params.jobUid,
    title: params.title,
    createdAt: params.createdAt || Date.now(),
    updatedAt: Date.now(),
    totalBytes: files.reduce((s, f) => s + (f.size || 0), 0),
    settings: {
      mode: mode.value,
      docType: docType.value,
      outputMode: outputMode.value,
      mergePerImage: mergePerImage.value,
      pricesOnly: pricesOnly.value,
      dualVerify: dualVerify.value,
      hydrogenJudge: hydrogenJudge.value,
      modelTier: modelTier.value,
      forceDemo: forceDemo.value,
      customHint: customHint.value,
    },
    files,
    itemQuoteTitles: params.quoteTitles,
  };
}

async function persistActiveCheckpoint(stoppedFlag?: boolean) {
  if (!activeCheckpointRef) return;
  activeCheckpointRef.itemStatuses = progressItems.value.map((p) => p.status);
  activeCheckpointRef.itemMessages = progressItems.value.map((p) => p.message);
  activeCheckpointRef.itemQuoteTitles = progressItems.value.map((p) => p.quoteTitle);
  if (stoppedFlag !== undefined) {
    activeCheckpointRef.stoppedByUser = stoppedFlag;
  }
  activeCheckpointRef.updatedAt = Date.now();
  await saveBatchCheckpoint(activeCheckpointRef);
  pendingCheckpoint.value = {
    ...activeCheckpointRef,
    itemStatuses: [...activeCheckpointRef.itemStatuses],
    itemMessages: [...activeCheckpointRef.itemMessages],
    itemQuoteTitles: [...activeCheckpointRef.itemQuoteTitles],
    sliceProgress: { ...activeCheckpointRef.sliceProgress },
  };
}

function stopCurrentBatch() {
  if (!extracting.value || stopRequested.value) return;
  stopRequested.value = true;
  stoppedByUser.value = true;
  batchAbortController?.abort();
  ElMessage.info("正在安全停止任务并保存当前断点，已完成的表格已安全归档至 B2");
}

async function discardCheckpoint() {
  if (extracting.value) return;
  await clearBatchCheckpoint();
  activeCheckpointRef = null;
  pendingCheckpoint.value = null;
  stoppedByUser.value = false;
  progressItems.value = [];
  lastBatchSnapshot.value = [];
  lastBatchCollected.value = [];
  rebuildArchivePreviewUrls();
  ElMessage.success("已清空本地断点缓存");
}

async function waitForOnlineIfNeeded(
  myIdx: number,
  setItemMsg: (m: string) => void,
  signal: AbortSignal
): Promise<boolean> {
  networkPaused.value = true;
  networkPausedSec.value = 0;
  try {
    const recovered = await waitForNetworkRecovery({
      probeHealth: async () => {
        try {
          await fetchHealth();
          return true;
        } catch {
          return false;
        }
      },
      onTick: (sec) => {
        networkPausedSec.value = sec;
        setItemMsg(`网络已断开，自动暂停等待联网恢复 (${sec}s)...`);
      },
      signal,
    });
    return recovered;
  } finally {
    networkPaused.value = false;
    networkPausedSec.value = 0;
  }
}

async function runBatchIndices(
  jobUid: string,
  snapshot: QueuedImage[],
  collected: Array<QuotationGroup | null>,
  targetIndices: number[],
  signal: AbortSignal,
  options?: { isSingleRerun?: boolean; backendItemIndexMap?: Record<number, number> }
) {
  if (targetIndices.length === 0) return;
  const isSingleRerun = Boolean(options?.isSingleRerun);
  const backendItemIndexMap = options?.backendItemIndexMap;

  // 自适应提速与稳准节流策略：
  // - 读取后端配置 Key 数量：>=2 把 Key 时，第 2..N 段启用 2 并发 + 2.2s 双核节拍；遇任意 RPM 429 自动降速回退至 1 并发 + 4.5s！
  // - Hydrogen 复核独立占用 gemini-4-hydrogen 通道，改为后台异步队列并行执行，绝不阻塞下一段 Flash Lite 提取！
  const imageConcurrency = 1;
  let rpmThrottled = false;
  const getMinDualCycleMs = () => (!rpmThrottled && geminiKeyCount.value >= 2 ? 2200 : 4500);
  let cursor = 0;

  const worker = async () => {
    while (cursor < targetIndices.length) {
      if (signal.aborted || stopRequested.value) break;
      const myIdx = targetIndices[cursor++];
      const qItem = snapshot[myIdx];
      if (!qItem || !progressItems.value[myIdx]) continue;

      let imageAborted = false;
      const setItemProgressMsg = (msg: string) => {
        if (!imageAborted && progressItems.value[myIdx]) {
          progressItems.value[myIdx].message = msg;
        }
      };

      progressItems.value[myIdx].status = "processing";
      setItemProgressMsg(
        dualVerify.value
          ? geminiKeyCount.value >= 2
            ? `正在进行双模型交叉核验（${geminiKeyCount.value} Key 自适应加速）并归档 B2...`
            : "正在进行双模型交叉核验（稳准模式）并归档 B2..."
          : "正在进行长图 AI 结构识别并归档 B2..."
      );

      try {
        const slicePlan = await splitLongImageSmart(qItem.file);
        if (signal.aborted || stopRequested.value) {
          throw new TaskAbortedError();
        }
        const slices = slicePlan.files;
        if (slices.length <= 1) {
          const targetFile = slices[0] || qItem.file;
          const useDecoupledSingleHydrogen =
            dualVerify.value && hydrogenJudge.value && mode.value === "excel" && !forceDemo.value;

          if (useDecoupledSingleHydrogen) {
            // 单图与长图统一走独立 Hydrogen 45s 裁决管线：先提取再按需独享 45s 裁决，避免单张密表内联超时
            let singleSliceRes: Record<string, unknown> | null = null;
            let lastSingleErr: unknown = null;
            let lastSingleReason = "";
            const maxSingleAttempts = 3;

            for (let attempt = 1; attempt <= maxSingleAttempts; attempt++) {
              if (signal.aborted || stopRequested.value) throw new TaskAbortedError();
              const useDual = attempt <= 2;
              const startedAt = Date.now();
              if (attempt > 1) {
                setItemProgressMsg(
                  !useDual
                    ? `持续${lastSingleReason || "模型波动"}，切换单模型+强视觉保底重试 (${attempt}/${maxSingleAttempts})...`
                    : `${lastSingleReason || "模型波动"}，冷却后自动重试 (${attempt}/${maxSingleAttempts})...`
                );
              }
              try {
                const res = await extractSlice({
                  file: targetFile,
                  sliceIndex: 0,
                  mode: mode.value,
                  forceDemo: forceDemo.value,
                  customHint: customHint.value,
                  modelTier: modelTier.value,
                  pricesOnly: docType.value === "general" ? false : pricesOnly.value,
                  docType: docType.value,
                  dualVerify: useDual,
                  hydrogenJudge: false,
                  signal,
                });
                const rawSheetsArr = Array.isArray(res.raw_sheets)
                  ? (res.raw_sheets as Array<{ warnings?: unknown[] }>)
                  : [];
                const unresolvedCnt = rawSheetsArr.reduce(
                  (acc, sh) => acc + (Array.isArray(sh?.warnings) ? sh.warnings.length : 0),
                  0
                );
                if (useDual && unresolvedCnt > 0 && !signal.aborted) {
                  setItemProgressMsg(`检出 ${unresolvedCnt} 处分歧，正在调用独立 Hydrogen 旗舰看图复核 (45s 专享)...`);
                  try {
                    const judged = await judgeSliceConflicts({
                      file: targetFile,
                      rawSheets: rawSheetsArr,
                      quoteTitle: String(res.quote_title || qItem.file.name || ""),
                      signal,
                    });
                    if (Array.isArray(judged.raw_sheets)) {
                      res.raw_sheets = judged.raw_sheets;
                    }
                    res.hydrogen_fixed_count = judged.fixed_count || 0;
                    res.hydrogen_status = judged.status || "";
                    res.hydrogen_detail = judged.detail || "";
                  } catch (jErr) {
                    if (isRequestCanceledError(jErr) || signal.aborted || stopRequested.value) {
                      throw new TaskAbortedError();
                    }
                    res.hydrogen_status = "error";
                  }
                }
                singleSliceRes = res;
                if (!signal.aborted) {
                  const elapsed = Date.now() - startedAt;
                  const minCycle = getMinDualCycleMs();
                  if (elapsed < minCycle) {
                    await workerSleep(minCycle - elapsed, signal);
                  }
                }
                break;
              } catch (err) {
                if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
                  throw new TaskAbortedError();
                }
                if (isNetworkOfflineError(err)) {
                  const ok = await waitForOnlineIfNeeded(myIdx, setItemProgressMsg, signal);
                  if (ok) {
                    attempt--;
                    continue;
                  }
                }
                if (isRateLimitRpmError(err)) {
                  rpmThrottled = true;
                }
                lastSingleErr = err;
                lastSingleReason = summarizeFluctuationReason(err);
                if (isFatalNonRetryableError(err) || attempt >= maxSingleAttempts) {
                  throw err;
                }
                const waitMs = isRateLimitRpmError(err)
                  ? [0, 10000, 20000][attempt] || 20000
                  : [0, 2500, 5000][attempt] || 5000;
                setItemProgressMsg(
                  `${lastSingleReason}，冷却 ${Math.round(waitMs / 1000)} 秒后自动重试 (${attempt + 1}/${maxSingleAttempts})...`
                );
                await workerSleep(waitMs, signal);
              }
            }
            if (!singleSliceRes) {
              throw lastSingleErr instanceof Error ? lastSingleErr : new Error("图片提取失败");
            }

            setItemProgressMsg("正在校验合并并归档至对象存储...");
            let committed: Awaited<ReturnType<typeof commitSlicedQuotation>> | null = null;
            for (let cAttempt = 1; cAttempt <= 3; cAttempt++) {
              try {
                committed = await commitSlicedQuotation({
                  jobUid,
                  itemIndex: backendItemIndexMap?.[myIdx] ?? myIdx,
                  sourceFilename: qItem.file.name,
                  fileSizeBytes: qItem.file.size,
                  mode: mode.value,
                  mergePerImage: mergePerImage.value,
                  docType: docType.value,
                  sliceResults: [singleSliceRes],
                  signal,
                });
                break;
              } catch (err) {
                if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
                  throw new TaskAbortedError();
                }
                if (isNetworkOfflineError(err)) {
                  const ok = await waitForOnlineIfNeeded(myIdx, setItemProgressMsg, signal);
                  if (ok) {
                    cAttempt--;
                    continue;
                  }
                }
                if (cAttempt >= 3) throw err;
                await workerSleep(2000 * cAttempt, signal);
              }
            }
            if (!committed?.quotation) {
              throw new Error("表格归档失败");
            }

            collected[myIdx] = committed.quotation;
            if (committed.quotation.suggest_split_sheets && snapshot.length === 1) {
              mergePerImage.value = false;
            }
            if (!committed.quotation.is_demo) {
              geminiConfigured.value = true;
              activeModel.value = committed.quotation.engine;
            }
            if (committed.quota) {
              quotaRemaining.value = committed.quota.remaining;
              quotaLimit.value = committed.quota.daily_limit;
              quotaUsed.value = committed.quota.used_count;
              quotaUnlimited.value = Boolean(committed.quota.unlimited || committed.quota.daily_limit <= 0);
              if (typeof committed.quota.gemini_key_count === "number" && committed.quota.gemini_key_count >= 1) {
                geminiKeyCount.value = committed.quota.gemini_key_count;
              }
            }
            const warnCnt = committed.quotation.merged_sheet.warnings?.length || 0;
            progressItems.value[myIdx].status = "completed";
            progressItems.value[myIdx].quoteTitle = committed.quotation.quote_title;
            progressItems.value[myIdx].message =
              warnCnt > 0
                ? `识别完成 (${committed.quotation.merged_sheet.rows.length} 行 · ${warnCnt} 处标黄核验)`
                : `识别完成 (${committed.quotation.merged_sheet.rows.length} 行 · 已存对象存储)`;
            if (activeCheckpointRef?.sliceProgress) {
              delete activeCheckpointRef.sliceProgress[myIdx];
            }
            await persistActiveCheckpoint();
          } else {
            let res: Awaited<ReturnType<typeof processBatchJobItem>> | null = null;
            let lastSingleErr: unknown = null;
            let lastSingleReason = "";
            const maxSingleAttempts = 3;

            for (let attempt = 1; attempt <= maxSingleAttempts; attempt++) {
              if (signal.aborted || stopRequested.value) throw new TaskAbortedError();
              const useDual = dualVerify.value && attempt <= 2;
              const startedAt = Date.now();
              if (attempt > 1) {
                setItemProgressMsg(
                  dualVerify.value && !useDual
                    ? `持续${lastSingleReason || "模型波动"}，切换单模型+强视觉保底重试 (${attempt}/${maxSingleAttempts})...`
                    : `${lastSingleReason || "模型波动"}，冷却后自动重试 (${attempt}/${maxSingleAttempts})...`
                );
              }
              try {
                res = await processBatchJobItem({
                  jobUid,
                  file: targetFile,
                  itemIndex: backendItemIndexMap?.[myIdx] ?? myIdx,
                  mode: mode.value,
                  forceDemo: forceDemo.value,
                  customHint: customHint.value,
                  mergePerImage: mergePerImage.value,
                  modelTier: modelTier.value,
                  pricesOnly: docType.value === "general" ? false : pricesOnly.value,
                  docType: docType.value,
                  dualVerify: useDual,
                  hydrogenJudge: false,
                  signal,
                });
                if (dualVerify.value && !signal.aborted) {
                  const elapsed = Date.now() - startedAt;
                  const minCycle = getMinDualCycleMs();
                  if (elapsed < minCycle) {
                    await workerSleep(minCycle - elapsed, signal);
                  }
                }
                break;
              } catch (err) {
                if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
                  throw new TaskAbortedError();
                }
                if (isNetworkOfflineError(err)) {
                  const ok = await waitForOnlineIfNeeded(myIdx, setItemProgressMsg, signal);
                  if (ok) {
                    attempt--;
                    continue;
                  }
                }
                if (isRateLimitRpmError(err)) {
                  rpmThrottled = true;
                }
                lastSingleErr = err;
                lastSingleReason = summarizeFluctuationReason(err);
                if (isFatalNonRetryableError(err) || attempt >= maxSingleAttempts) {
                  throw err;
                }
                const waitMs = isRateLimitRpmError(err)
                  ? [0, 10000, 20000][attempt] || 20000
                  : [0, 2500, 5000][attempt] || 5000;
                setItemProgressMsg(
                  `${lastSingleReason}，冷却 ${Math.round(waitMs / 1000)} 秒后自动重试 (${attempt + 1}/${maxSingleAttempts})...`
                );
                await workerSleep(waitMs, signal);
              }
            }
            if (!res) {
              throw lastSingleErr instanceof Error ? lastSingleErr : new Error("图片提取失败");
            }

            collected[myIdx] = res.quotation;
            if (res.quotation.suggest_split_sheets && snapshot.length === 1) {
              mergePerImage.value = false;
            }
            if (!res.quotation.is_demo) {
              geminiConfigured.value = true;
              activeModel.value = res.quotation.engine;
            }
            quotaRemaining.value = res.quota.remaining;
            quotaLimit.value = res.quota.daily_limit;
            quotaUsed.value = res.quota.used_count;
            quotaUnlimited.value = Boolean(res.quota.unlimited || res.quota.daily_limit <= 0);
            if (typeof res.quota.gemini_key_count === "number" && res.quota.gemini_key_count >= 1) {
              geminiKeyCount.value = res.quota.gemini_key_count;
            }

            progressItems.value[myIdx].status = "completed";
            progressItems.value[myIdx].quoteTitle = res.quotation.quote_title;
            progressItems.value[myIdx].message = `识别完成 (${res.quotation.merged_sheet.rows.length} 行 · 已存对象存储)`;
            if (activeCheckpointRef?.sliceProgress) {
              delete activeCheckpointRef.sliceProgress[myIdx];
            }
            await persistActiveCheckpoint();
          }
        } else {
          // 超长报价单 1250px 智能找缝切片 + 切片级 IndexedDB 断点复用 + Hydrogen 后台独立流水线并行复核
          const seamTag = slicePlan.seamMode === "smart_seam" ? "智能找缝" : "重叠防漏";
          const anchorTag = slicePlan.hasHeaderAnchor ? "·列头锚定" : "";
          const sliceResults: Array<Record<string, unknown> | null> = new Array(slices.length).fill(null);

          const existingSliceCp: SliceCheckpoint | undefined = isSingleRerun
            ? undefined
            : activeCheckpointRef?.sliceProgress?.[myIdx];
          let completedSlices = 0;
          if (existingSliceCp && existingSliceCp.totalSlices === slices.length && existingSliceCp.completedSlices) {
            for (const [kStr, v] of Object.entries(existingSliceCp.completedSlices)) {
              const kIdx = Number(kStr);
              if (Number.isInteger(kIdx) && kIdx >= 0 && kIdx < slices.length && v) {
                sliceResults[kIdx] = v;
                completedSlices++;
              }
            }
          }

          const saveSliceResultToCheckpoint = async (sIdx: number, resObj: Record<string, unknown>, headerHintStr: string) => {
            if (!activeCheckpointRef) return;
            const prev = activeCheckpointRef.sliceProgress[myIdx] || {
              totalSlices: slices.length,
              seamMode: slicePlan.seamMode,
              hasHeaderAnchor: slicePlan.hasHeaderAnchor,
              inheritedHeaderHint: headerHintStr,
              completedSlices: {},
            };
            prev.totalSlices = slices.length;
            prev.inheritedHeaderHint = headerHintStr || prev.inheritedHeaderHint;
            prev.completedSlices[sIdx] = resObj;
            activeCheckpointRef.sliceProgress[myIdx] = prev;
            await persistActiveCheckpoint();
          };

          // 独立 Hydrogen 异步串行流水线：占独立 gemini-4-hydrogen RPM 通道，绝不阻塞下一段 Flash Lite 切片提取
          let judgeChain: Promise<void> = Promise.resolve();
          let judgeTotalCount = 0;
          let judgeDoneCount = 0;
          const formatSliceProgressMsg = (extraNote = "") => {
            const paceTag = dualVerify.value
              ? !rpmThrottled && geminiKeyCount.value >= 2
                ? "双Key加速核验"
                : "匀速核验"
              : "提取进度";
            const judgeTag = judgeTotalCount > 0 ? ` · 后台Hydrogen(${judgeDoneCount}/${judgeTotalCount})` : "";
            return `${seamTag}分 ${slices.length} 段${anchorTag}，${paceTag} (${completedSlices}/${slices.length})${judgeTag}${extraNote}...`;
          };

          const runOneSlice = async (sIdx: number, hintStr: string): Promise<Record<string, unknown>> => {
            let lastSliceErr: unknown = null;
            let lastSliceReason = "";
            const maxAttempts = 3;
            for (let attempt = 1; attempt <= maxAttempts; attempt++) {
              if (imageAborted || signal.aborted || stopRequested.value) {
                throw new TaskAbortedError();
              }
              const useDualForSlice = dualVerify.value && attempt <= 2;
              const sliceStart = Date.now();
              if (attempt === 1) {
                setItemProgressMsg(formatSliceProgressMsg());
              } else if (dualVerify.value && !useDualForSlice) {
                setItemProgressMsg(
                  `第 ${sIdx + 1}/${slices.length} 段${lastSliceReason || "持续波动"}，切换单模型+强视觉保底重试 (${attempt}/${maxAttempts})...`
                );
              } else {
                setItemProgressMsg(
                  `第 ${sIdx + 1}/${slices.length} 段${lastSliceReason || "遇模型波动"}，冷却重试 (${attempt}/${maxAttempts})...`
                );
              }
              try {
                const res = await extractSlice({
                  file: slices[sIdx],
                  sliceIndex: sIdx,
                  mode: mode.value,
                  forceDemo: forceDemo.value,
                  customHint: hintStr,
                  modelTier: modelTier.value,
                  pricesOnly: docType.value === "general" ? false : pricesOnly.value,
                  docType: docType.value,
                  dualVerify: useDualForSlice,
                  // 多段切片走后台独立 /api/judge-conflicts 流水线，独享 45s 超时预算且不阻塞下一段提取
                  hydrogenJudge: false,
                  signal,
                });
                const isEmptyFooterSlice = Boolean(res.empty_non_table_slice);
                const rawSheetsArr = Array.isArray(res.raw_sheets)
                  ? (res.raw_sheets as Array<{ warnings?: unknown[] }>)
                  : [];
                const unresolvedCnt = rawSheetsArr.reduce(
                  (acc, sh) => acc + (Array.isArray(sh?.warnings) ? sh.warnings.length : 0),
                  0
                );
                completedSlices++;
                await saveSliceResultToCheckpoint(sIdx, res, hintStr);

                if (!isEmptyFooterSlice && useDualForSlice && hydrogenJudge.value && unresolvedCnt > 0 && !signal.aborted) {
                  judgeTotalCount++;
                  const runJudgeTask = async () => {
                    if (imageAborted || signal.aborted || stopRequested.value) return;
                    try {
                      const judged = await judgeSliceConflicts({
                        file: slices[sIdx],
                        rawSheets: rawSheetsArr,
                        quoteTitle: String(res.quote_title || qItem.file.name || ""),
                        signal,
                      });
                      if (Array.isArray(judged.raw_sheets)) {
                        res.raw_sheets = judged.raw_sheets;
                      }
                      res.hydrogen_fixed_count = judged.fixed_count || 0;
                      res.hydrogen_status = judged.status || "";
                      res.hydrogen_detail = judged.detail || "";
                      await saveSliceResultToCheckpoint(sIdx, res, hintStr);
                    } catch (jErr) {
                      if (isRequestCanceledError(jErr) || signal.aborted || stopRequested.value) {
                        throw new TaskAbortedError();
                      }
                      res.hydrogen_status = "error";
                    } finally {
                      judgeDoneCount++;
                      if (!imageAborted && !signal.aborted && !stopRequested.value) {
                        setItemProgressMsg(formatSliceProgressMsg());
                      }
                    }
                  };
                  judgeChain = judgeChain.then(runJudgeTask);
                }

                setItemProgressMsg(
                  isEmptyFooterSlice
                    ? `第 ${sIdx + 1}/${slices.length} 段确认无表格行（页脚已跳过，进度 ${completedSlices}/${slices.length}）...`
                    : formatSliceProgressMsg()
                );

                // 自适应双核节拍保护：2 Key 默认 2.2s，单 Key 或 429 降速后 4.5s
                if (dualVerify.value && completedSlices < slices.length && !signal.aborted) {
                  const elapsed = Date.now() - sliceStart;
                  const minCycle = getMinDualCycleMs();
                  if (elapsed < minCycle) {
                    await workerSleep(minCycle - elapsed, signal);
                  }
                }
                return res;
              } catch (err) {
                if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
                  throw new TaskAbortedError();
                }
                if (isNetworkOfflineError(err)) {
                  const ok = await waitForOnlineIfNeeded(myIdx, setItemProgressMsg, signal);
                  if (ok) {
                    attempt--;
                    continue;
                  }
                }
                if (isRateLimitRpmError(err)) {
                  rpmThrottled = true;
                }
                lastSliceErr = err;
                lastSliceReason = summarizeFluctuationReason(err);
                if (isFatalNonRetryableError(err)) {
                  throw err;
                }
                if (attempt < maxAttempts) {
                  const isRpm = isRateLimitRpmError(err);
                  const waitMs = isRpm
                    ? [0, 10000, 20000][attempt] || 20000
                    : [0, 2500, 5000][attempt] || 5000;
                  setItemProgressMsg(
                    `第 ${sIdx + 1}/${slices.length} 段${lastSliceReason}，冷却 ${Math.round(waitMs / 1000)} 秒后续跑 (${attempt + 1}/${maxAttempts})...`
                  );
                  await workerSleep(waitMs, signal);
                }
              }
            }
            throw lastSliceErr instanceof Error ? lastSliceErr : new Error(`第 ${sIdx + 1} 段识别失败`);
          };

          // 1. 先提取（或复用断点中已缓存的）第 1 段以获得最准确的列头结构
          const baseHint = customHint.value.trim();
          const firstRes = sliceResults[0] || (await runOneSlice(0, baseHint));
          sliceResults[0] = firstRes;

          let inheritedHeaderHint = existingSliceCp?.inheritedHeaderHint || baseHint;
          if (!existingSliceCp?.inheritedHeaderHint) {
            const rawList = (firstRes.raw_sheets as Array<{ headers?: string[] }> | undefined) || [];
            const firstHeaders = rawList[0]?.headers;
            if (firstHeaders?.length) {
              // 检测第 1 段列头是否存在重名非占位列（如主模型把「靓机 / 小花」两列误读成同一名称），防止错表头传染给第 2..N 段切片
              const seenHdr = new Set<string>();
              let hasDupHeader = false;
              for (const rawH of firstHeaders) {
                const hNorm = String(rawH || "").replace(/[\s\-—–－_/／\\~·•]+/g, "").toLowerCase();
                if (!hNorm || hNorm === "n/a" || hNorm === "null" || hNorm === "none") continue;
                if (seenHdr.has(hNorm)) {
                  hasDupHeader = true;
                  break;
                }
                seenHdr.add(hNorm);
              }
              const colSpecNote = hasDupHeader
                ? `This slice continues the same table with EXACTLY ${firstHeaders.length} columns. Read every column header directly from the visual header strip rather than assuming repeated names. `
                : `This slice continues the same table. Keep the EXACT ${firstHeaders.length} columns in order: [${firstHeaders.join(" | ")}]. `;
              const contNote =
                colSpecNote +
                (slicePlan.hasHeaderAnchor
                  ? "The top strip above the red horizontal bar is ONLY a visual header reference—extract ONLY data rows below the red bar. "
                  : "") +
                "Keep '-' or empty placeholder slots for blank cells and do NOT shift columns left or omit rightmost columns.";
              inheritedHeaderHint = inheritedHeaderHint ? `${inheritedHeaderHint}\n${contNote}` : contNote;
            }
          }

          // 2. 第 2..N 段：双 Key 自适应 2 并发（遇 429 自动退回单并发），单模型 2 并发+600ms 间隔
          const remainingSliceIndices: number[] = [];
          for (let s = 1; s < slices.length; s++) {
            if (!sliceResults[s]) remainingSliceIndices.push(s);
          }

          const sliceConcurrency = dualVerify.value
            ? !rpmThrottled && geminiKeyCount.value >= 2
              ? Math.min(2, Math.max(1, remainingSliceIndices.length))
              : 1
            : Math.min(2, Math.max(1, remainingSliceIndices.length));
          let sliceCursor = 0;
          const sliceWorker = async (workerIdx: number) => {
            while (sliceCursor < remainingSliceIndices.length && !imageAborted && !signal.aborted && !stopRequested.value) {
              // 熔断降速：若运行中触发过 RPM 429，副 Worker 立即退出让主 Worker 串行稳跑
              if (workerIdx > 0 && dualVerify.value && rpmThrottled) break;
              const curS = remainingSliceIndices[sliceCursor++];
              sliceResults[curS] = await runOneSlice(curS, inheritedHeaderHint);
              if (!dualVerify.value && sliceCursor < remainingSliceIndices.length && !imageAborted && !signal.aborted) {
                await workerSleep(600, signal);
              }
            }
          };
          if (remainingSliceIndices.length > 0) {
            await Promise.all(Array.from({ length: sliceConcurrency }, (_, wIdx) => sliceWorker(wIdx)));
          }
          if (judgeTotalCount > judgeDoneCount && !signal.aborted && !stopRequested.value) {
            setItemProgressMsg(
              `全部 ${slices.length} 段提取完成，等待后台 Hydrogen 旗舰复核收尾 (${judgeDoneCount}/${judgeTotalCount})...`
            );
          }
          await judgeChain;
          if (signal.aborted || stopRequested.value) {
            throw new TaskAbortedError();
          }

          setItemProgressMsg(`正在全局去重拼接 ${slices.length} 段并做异常自检...`);
          let committed: Awaited<ReturnType<typeof commitSlicedQuotation>> | null = null;
          for (let cAttempt = 1; cAttempt <= 3; cAttempt++) {
            try {
              committed = await commitSlicedQuotation({
                jobUid,
                itemIndex: backendItemIndexMap?.[myIdx] ?? myIdx,
                sourceFilename: qItem.file.name,
                fileSizeBytes: qItem.file.size,
                mode: mode.value,
                mergePerImage: mergePerImage.value,
                docType: docType.value,
                sliceResults: sliceResults.filter((x): x is Record<string, unknown> => x !== null),
                signal,
              });
              break;
            } catch (err) {
              if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
                throw new TaskAbortedError();
              }
              if (isNetworkOfflineError(err)) {
                const ok = await waitForOnlineIfNeeded(myIdx, setItemProgressMsg, signal);
                if (ok) {
                  cAttempt--;
                  continue;
                }
              }
              if (cAttempt >= 3) throw err;
              await workerSleep(2000 * cAttempt, signal);
            }
          }
          if (!committed?.quotation) {
            throw new Error("长图合并归档失败");
          }
          collected[myIdx] = committed.quotation;
          if (committed.quotation.suggest_split_sheets && snapshot.length === 1) {
            mergePerImage.value = false;
          }
          if (!committed.quotation.is_demo) {
            geminiConfigured.value = true;
            activeModel.value = committed.quotation.engine;
          }
          if (committed.quota) {
            quotaRemaining.value = committed.quota.remaining;
            quotaLimit.value = committed.quota.daily_limit;
            quotaUsed.value = committed.quota.used_count;
            quotaUnlimited.value = Boolean(committed.quota.unlimited || committed.quota.daily_limit <= 0);
            if (typeof committed.quota.gemini_key_count === "number" && committed.quota.gemini_key_count >= 1) {
              geminiKeyCount.value = committed.quota.gemini_key_count;
            }
          }
          const warnCnt = committed.quotation.merged_sheet.warnings?.length || 0;
          progressItems.value[myIdx].status = "completed";
          progressItems.value[myIdx].quoteTitle = committed.quotation.quote_title;
          progressItems.value[myIdx].message =
            warnCnt > 0
              ? `${seamTag} ${slices.length} 段完成 (${committed.quotation.merged_sheet.rows.length} 行 · ${warnCnt} 处标黄核验)`
              : `${seamTag} ${slices.length} 段完成 (${committed.quotation.merged_sheet.rows.length} 行 · 已存 B2)`;
          if (activeCheckpointRef?.sliceProgress) {
            delete activeCheckpointRef.sliceProgress[myIdx];
          }
          await persistActiveCheckpoint();
        }

        // 实时把已完成报价单展示进工作台（单张重跑时交由外层精确原位替换，避免覆盖其他表）
        if (!isSingleRerun) {
          quotations.value = collected.filter((x): x is QuotationGroup => x !== null);
        }
      } catch (err) {
        imageAborted = true;
        if (isRequestCanceledError(err) || signal.aborted || stopRequested.value) {
          if (progressItems.value[myIdx].status !== "completed") {
            progressItems.value[myIdx].status = "pending";
            progressItems.value[myIdx].message = "已手动停止（断点已保存，可随时继续）";
          }
          await persistActiveCheckpoint(true);
          break;
        }
        progressItems.value[myIdx].status = "failed";
        progressItems.value[myIdx].message = extractApiError(err);
        await persistActiveCheckpoint();
      }
    }
  };

  await Promise.all(Array.from({ length: imageConcurrency }, () => worker()));
}

async function executeManagedBatchRun(params: {
  jobUid: string;
  snapshot: QueuedImage[];
  collected: Array<QuotationGroup | null>;
  targetIndices: number[];
  enableAutoRescue: boolean;
}) {
  const { jobUid, snapshot, collected, targetIndices, enableAutoRescue } = params;
  extracting.value = true;
  stopRequested.value = false;
  stoppedByUser.value = false;
  networkPaused.value = false;
  autoRescuing.value = false;

  batchAbortController = new AbortController();
  const signal = batchAbortController.signal;

  activeKeepAlive?.release();
  activeKeepAlive = await acquireBatchKeepAlive();

  stopHeartbeat();
  heartbeatTimer = window.setInterval(() => {
    sendJobHeartbeat(jobUid, clientSessionId).catch(() => {});
  }, 20000);

  try {
    await runBatchIndices(jobUid, snapshot, collected, targetIndices, signal);

    // 无人值守尾声静默自动补跑 1 轮：仅针对非 RPD 耗尽/非致命错误的偶发失败项
    if (enableAutoRescue && !stopRequested.value && !signal.aborted) {
      const autoRescueIndices: number[] = [];
      for (let i = 0; i < progressItems.value.length; i++) {
        const p = progressItems.value[i];
        if (p.status === "failed" && snapshot[i] && !isNonAutoRescuableErrorMessage(p.message)) {
          autoRescueIndices.push(i);
        }
      }
      if (autoRescueIndices.length > 0) {
        autoRescuing.value = true;
        for (const idx of autoRescueIndices) {
          progressItems.value[idx].status = "pending";
          progressItems.value[idx].message = "首轮偶发波动，冷却 15 秒后自动静默补跑...";
        }
        try {
          await workerSleep(15000, signal);
          if (!stopRequested.value && !signal.aborted) {
            await runBatchIndices(jobUid, snapshot, collected, autoRescueIndices, signal);
          }
        } catch (err) {
          if (!isRequestCanceledError(err)) {
            throw err;
          }
        } finally {
          autoRescuing.value = false;
        }
      }
    }

    const validQuotations = collected.filter((x): x is QuotationGroup => x !== null);
    quotations.value = validQuotations;

    // 无论是否手动停止，均执行轻量级 finalize 释放多机锁并将已完成表格打包进 B2
    try {
      await finalizeJobWithRetry(jobUid);
    } catch {
      // 网络断开时保留断点，待下次续跑再收尾
    }

    const allCompleted = progressItems.value.length > 0 && progressItems.value.every((p) => p.status === "completed");
    if (allCompleted) {
      const archiveTitle =
        activeCheckpointRef?.title ||
        (snapshot.length === 1
          ? snapshot[0].file.name.replace(/\.[^.]+$/, "")
          : `批量表格_${snapshot.length}份`);
      const archive = buildRecentArchiveFromSnapshot({
        jobUid,
        title: archiveTitle,
        snapshot,
        quoteTitles: progressItems.value.map((p, i) => p.quoteTitle || collected[i]?.quote_title || p.filename),
        createdAt: activeCheckpointRef?.createdAt || Date.now(),
      });
      await saveRecentBatchArchive(archive);
      recentBatchArchive.value = archive;
      await clearBatchCheckpoint();
      activeCheckpointRef = null;
      pendingCheckpoint.value = null;
      activeEditorJobUid.value = jobUid;
      stoppedByUser.value = false;
      rebuildArchivePreviewUrls();
      ElMessage.success(`全部 ${validQuotations.length} 份表格已提取并打包归档！（本地已缓存本批原图支持随时重跑）`);
      await nextTick();
      editorAnchorRef.value?.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (stopRequested.value) {
      stoppedByUser.value = true;
      await persistActiveCheckpoint(true);
      const rem = progressItems.value.filter((p) => p.status !== "completed").length;
      ElMessage.warning(`任务已停止：已完成 ${validQuotations.length}/${snapshot.length} 份（已归档 B2），剩余 ${rem} 份已保留断点`);
    } else if (validQuotations.length > 0) {
      await persistActiveCheckpoint(false);
      ElMessage.warning(`已完成 ${validQuotations.length}/${snapshot.length} 份，可点击「仅重试失败图片」补齐剩余文件`);
      await nextTick();
      editorAnchorRef.value?.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      await persistActiveCheckpoint(false);
      ElMessage.error("本批次图片未能提取成功，请查看卡片具体提示或点击「仅重试失败图片」");
    }
  } catch (err) {
    if (!isRequestCanceledError(err)) {
      ElMessage.error(extractApiError(err));
    }
  } finally {
    stopHeartbeat();
    activeKeepAlive?.release();
    activeKeepAlive = null;
    batchAbortController = null;
    extracting.value = false;
    stopRequested.value = false;
    networkPaused.value = false;
    autoRescuing.value = false;
    checkOtherActiveJobs();
  }
}

async function startBatchExtraction() {
  if (queue.value.length === 0 || extracting.value) return;

  // 开跑前实时检测另一台设备是否正在执行任务（软提醒 + 二次确认，防撞车限流）
  try {
    const activeInfo = await fetchActiveJobs(clientSessionId);
    otherActiveJobs.value = activeInfo.other_active_jobs || [];
    if (activeInfo.has_other_active && activeInfo.other_active_jobs.length > 0) {
      const running = activeInfo.other_active_jobs[0];
      try {
        await ElMessageBox.confirm(
          `检测到另一台设备正在处理「${running.title}」（当前进度 ${running.completed_items}/${running.total_items}，已运行 ${formatElapsed(running.elapsed_seconds)}）。同时运行容易触发模型并发限流，建议稍等片刻再开始。`,
          "另一台设备正在运行中",
          {
            confirmButtonText: "仍然立即开始",
            cancelButtonText: "先等一下",
            type: "warning",
          }
        );
      } catch {
        return;
      }
    }
  } catch {
    // 忽略检测网络抖动，不阻断正常使用
  }

  const snapshot = [...queue.value];
  const collected: Array<QuotationGroup | null> = new Array(snapshot.length).fill(null);
  lastBatchSnapshot.value = snapshot;
  lastBatchCollected.value = collected;
  lastBatchJobUid.value = "";
  stoppedByUser.value = false;

  progressItems.value = snapshot.map((q) => ({
    id: q.id,
    filename: q.file.name,
    quoteTitle: "",
    status: "pending",
    message: "等待分片调度...",
  }));

  try {
    const batchTitle =
      snapshot.length === 1
        ? snapshot[0].file.name.replace(/\.[^.]+$/, "")
        : `批量表格_${snapshot.length}份`;

    const createdJob = await createBatchJob({
      title: batchTitle,
      mode: mode.value,
      outputMode: outputMode.value,
      mergePerImage: mergePerImage.value,
      totalItems: snapshot.length,
      clientId: clientSessionId,
    });
    lastBatchJobUid.value = createdJob.job_uid;
    activeEditorJobUid.value = createdJob.job_uid;

    // 新一批开跑即自动替换清理上一批原图缓存，保证本地永远最多仅占用最近 1 批空间
    await clearRecentBatchArchive();
    recentBatchArchive.value = null;
    revokeArchivePreviewUrls();

    // 立即将全部原图与任务配置落盘至 IndexedDB，确保任何中断/休眠/刷新均可一键续跑！
    activeCheckpointRef = {
      version: 1,
      jobUid: createdJob.job_uid,
      title: batchTitle,
      createdAt: Date.now(),
      updatedAt: Date.now(),
      stoppedByUser: false,
      settings: {
        mode: mode.value,
        docType: docType.value,
        outputMode: outputMode.value,
        mergePerImage: mergePerImage.value,
        pricesOnly: pricesOnly.value,
        dualVerify: dualVerify.value,
        hydrogenJudge: hydrogenJudge.value,
        modelTier: modelTier.value,
        forceDemo: forceDemo.value,
        customHint: customHint.value,
      },
      files: snapshot.map((q) => ({
        id: q.id,
        name: q.file.name,
        type: q.file.type || "image/png",
        size: q.file.size,
        blob: q.file,
      })),
      itemStatuses: progressItems.value.map((p) => p.status),
      itemMessages: progressItems.value.map((p) => p.message),
      itemQuoteTitles: progressItems.value.map((p) => p.quoteTitle),
      sliceProgress: {},
    };
    await persistActiveCheckpoint(false);

    const allIndices = snapshot.map((_, i) => i);
    await executeManagedBatchRun({
      jobUid: createdJob.job_uid,
      snapshot,
      collected,
      targetIndices: allIndices,
      enableAutoRescue: true,
    });
  } catch (err) {
    ElMessage.error(extractApiError(err));
  }
}

async function resumeFromCheckpoint() {
  if (extracting.value) return;
  const cp = activeCheckpointRef || pendingCheckpoint.value || (await loadBatchCheckpoint());
  if (!cp || cp.files.length === 0) {
    ElMessage.info("当前没有可恢复的断点任务");
    return;
  }

  // 还原任务配置与原图队列
  mode.value = cp.settings.mode;
  docType.value = cp.settings.docType;
  outputMode.value = cp.settings.outputMode;
  mergePerImage.value = cp.settings.mergePerImage;
  pricesOnly.value = cp.settings.pricesOnly;
  dualVerify.value = cp.settings.dualVerify;
  hydrogenJudge.value = cp.settings.hydrogenJudge ?? true;
  modelTier.value = cp.settings.modelTier;
  forceDemo.value = cp.settings.forceDemo;
  customHint.value = cp.settings.customHint;

  const restoredSnapshot: QueuedImage[] = cp.files.map((entry, idx) => {
    const existing = lastBatchSnapshot.value[idx];
    if (existing && existing.id === entry.id) {
      return existing;
    }
    const f = checkpointEntryToFile(entry);
    return {
      id: entry.id,
      file: f,
      previewUrl: URL.createObjectURL(f),
    };
  });

  const collected: Array<QuotationGroup | null> = new Array(restoredSnapshot.length).fill(null);
  // 优先复用当前内存里已有的已完成表格
  for (let i = 0; i < restoredSnapshot.length; i++) {
    if (lastBatchCollected.value[i]) {
      collected[i] = lastBatchCollected.value[i];
    }
  }

  progressItems.value = restoredSnapshot.map((q, idx) => ({
    id: q.id,
    filename: q.file.name,
    quoteTitle: cp.itemQuoteTitles[idx] || "",
    status: cp.itemStatuses[idx] === "completed" ? "completed" : "pending",
    message: cp.itemStatuses[idx] === "completed" ? (cp.itemMessages[idx] || "已完成 · 已存 B2") : "等待从断点续跑...",
  }));

  let activeJobUid = cp.jobUid;
  try {
    // 与云端批次对齐：确认服务端已实际落盘的 completed_indices，避免重复消耗 API
    const resumedInfo = await resumeBatchJob(cp.jobUid, clientSessionId);
    for (const doneIdx of resumedInfo.completed_indices || []) {
      if (doneIdx >= 0 && doneIdx < progressItems.value.length) {
        progressItems.value[doneIdx].status = "completed";
        const meta = resumedInfo.completed_meta?.[String(doneIdx)];
        if (meta?.quote_title) {
          progressItems.value[doneIdx].quoteTitle = meta.quote_title;
        }
        progressItems.value[doneIdx].message = meta
          ? `已完成 (${meta.row_count} 行 · 已存 B2)`
          : "已完成 · 已存 B2";
      }
    }
    // 若内存缺少已完成表格，顺便从云端载回以便跑完后编辑器展示完整列表
    const hasLoadedInMem = collected.some((c) => c !== null);
    if ((resumedInfo.completed_indices || []).length > 0 && !hasLoadedInMem) {
      try {
        const loaded = await loadJobIntoEditor(cp.jobUid);
        const byName = new Map<string, QuotationGroup>();
        for (const qg of loaded.quotations || []) {
          byName.set(qg.source_filename, qg);
        }
        for (let i = 0; i < restoredSnapshot.length; i++) {
          const hit = byName.get(restoredSnapshot[i].file.name);
          if (hit) collected[i] = hit;
        }
        quotations.value = collected.filter((x): x is QuotationGroup => x !== null);
      } catch {
        // 即使回载失败，也不阻断剩余图片的续跑与最终 B2 打包
      }
    }
  } catch (err) {
    // 若原云端批次已被用户在转换记录里删除，自动建新批次跑剩余图片
    if (axios.isAxiosError(err) && err.response?.status === 404) {
      const remCount = progressItems.value.filter((p) => p.status !== "completed").length;
      const newJob = await createBatchJob({
        title: `${cp.title}_续跑`,
        mode: mode.value,
        outputMode: outputMode.value,
        mergePerImage: mergePerImage.value,
        totalItems: remCount,
        clientId: clientSessionId,
      });
      activeJobUid = newJob.job_uid;
      cp.jobUid = activeJobUid;
    } else {
      ElMessage.error(extractApiError(err));
      return;
    }
  }

  const remainingIndices: number[] = [];
  for (let i = 0; i < progressItems.value.length; i++) {
    if (progressItems.value[i].status !== "completed") {
      remainingIndices.push(i);
    }
  }

  lastBatchJobUid.value = activeJobUid;
  activeEditorJobUid.value = activeJobUid;
  lastBatchSnapshot.value = restoredSnapshot;
  lastBatchCollected.value = collected;
  activeCheckpointRef = {
    ...cp,
    jobUid: activeJobUid,
    stoppedByUser: false,
  };
  await persistActiveCheckpoint(false);

  if (remainingIndices.length === 0) {
    await finalizeJobWithRetry(activeJobUid);
    const archive = buildRecentArchiveFromSnapshot({
      jobUid: activeJobUid,
      title: cp.title,
      snapshot: restoredSnapshot,
      quoteTitles: progressItems.value.map((p, i) => p.quoteTitle || collected[i]?.quote_title || p.filename),
      createdAt: cp.createdAt,
    });
    await saveRecentBatchArchive(archive);
    recentBatchArchive.value = archive;
    await clearBatchCheckpoint();
    activeCheckpointRef = null;
    pendingCheckpoint.value = null;
    rebuildArchivePreviewUrls();
    ElMessage.success("断点任务中的所有图片均已完成并归档至 B2！");
    return;
  }

  ElMessage.success(`已从断点恢复，继续处理剩余 ${remainingIndices.length} 份表格...`);
  await executeManagedBatchRun({
    jobUid: activeJobUid,
    snapshot: restoredSnapshot,
    collected,
    targetIndices: remainingIndices,
    enableAutoRescue: true,
  });
}

async function retryFailedItems() {
  if (extracting.value || !lastBatchJobUid.value || lastBatchSnapshot.value.length === 0) return;
  const failedIndices: number[] = [];
  for (let i = 0; i < progressItems.value.length; i++) {
    if (progressItems.value[i].status === "failed" && lastBatchSnapshot.value[i]) {
      failedIndices.push(i);
      progressItems.value[i].status = "pending";
      progressItems.value[i].message = "排队等待补跑重试...";
    }
  }
  if (failedIndices.length === 0) return;

  try {
    await resumeBatchJob(lastBatchJobUid.value, clientSessionId);
  } catch {
    // 若续期失败仍继续尝试补跑
  }

  await executeManagedBatchRun({
    jobUid: lastBatchJobUid.value,
    snapshot: lastBatchSnapshot.value,
    collected: lastBatchCollected.value,
    targetIndices: failedIndices,
    enableAutoRescue: false,
  });
}

function formatCurrentRerunParamsSummary(): string {
  const modelText = dualVerify.value
    ? hydrogenJudge.value
      ? "双模型交叉核验 + Hydrogen旗舰复核"
      : "双模型交叉核验"
    : "单模型";
  const docText =
    docType.value === "auto" ? "智能自动" : docType.value === "quotation" ? "报价单" : "通用表";
  const noteText =
    docType.value === "general"
      ? "完整表格"
      : pricesOnly.value
      ? "仅提机型+价格"
      : "完整保留备注";
  const hintText = customHint.value.trim() ? " · 含自定义提示词" : "";
  return `${modelText} · ${docText} · ${noteText}${hintText}`;
}

async function handleRerunFromEditor(quoteIdx: number) {
  const itemIdx = resolveQuotationToSourceIndex(quoteIdx);
  if (itemIdx < 0) {
    ElMessage.warning("本地未找到该图的原图缓存（仅保留最近 1 批），请重新上传原图后再提取");
    return;
  }
  await rerunSingleImage({ itemIndex: itemIdx, quoteIdx });
}

async function handleRejudgeWarningsFromEditor(quoteIdx: number, subSheetIdx?: number) {
  if (extracting.value || rejudgingQuoteIdx.value !== null) return;
  const q = quotations.value[quoteIdx];
  if (!q) return;
  const isSplit = (!mergePerImage.value || Boolean(q.suggest_split_sheets)) && (q.raw_sheets?.length || 0) > 1;
  const targetSheet = isSplit ? q.raw_sheets?.[subSheetIdx ?? 0] || q.merged_sheet : q.merged_sheet;
  const warnings = targetSheet?.warnings || [];
  if (warnings.length === 0) {
    ElMessage.info("当前表格已全部校验通过，无需补核");
    return;
  }

  const itemIdx = resolveQuotationToSourceIndex(quoteIdx);
  if (itemIdx < 0) {
    ElMessage.warning("本地未找到该图的原图缓存（仅保留最近 1 批），无法调用 Hydrogen 看图补核");
    return;
  }

  const cachedBatch = latestLocalImageBatch.value;
  let targetFile: File | null = null;
  if (
    lastBatchSnapshot.value.length > 0 &&
    lastBatchSnapshot.value[itemIdx] &&
    (!cachedBatch || !lastBatchJobUid.value || lastBatchJobUid.value === cachedBatch.jobUid)
  ) {
    targetFile = lastBatchSnapshot.value[itemIdx].file;
  } else if (cachedBatch && cachedBatch.files[itemIdx]) {
    targetFile = checkpointEntryToFile(cachedBatch.files[itemIdx]);
  }
  if (!targetFile) {
    ElMessage.warning("本地未找到该图的原图缓存，请重新上传原图");
    return;
  }

  rejudgingQuoteIdx.value = quoteIdx;
  try {
    const slicePlan = await splitLongImageSmart(targetFile);
    const slices = slicePlan.files;
    const nextQuotations: QuotationGroup[] = JSON.parse(JSON.stringify(quotations.value));
    const nextQ = nextQuotations[quoteIdx];
    const nextSheet = isSplit
      ? nextQ.raw_sheets?.[subSheetIdx ?? 0] || nextQ.merged_sheet
      : nextQ.merged_sheet;

    let totalFixed = 0;
    let lastStatus = "";
    let lastDetail = "";

    if (slices.length <= 1) {
      const judged = await judgeSliceConflicts({
        file: slices[0] || targetFile,
        rawSheets: [nextSheet],
        quoteTitle: nextQ.quote_title || targetFile.name,
      });
      if (Array.isArray(judged.raw_sheets) && judged.raw_sheets[0]) {
        const updated = judged.raw_sheets[0] as typeof nextSheet;
        nextSheet.rows = updated.rows || nextSheet.rows;
        nextSheet.warnings = updated.warnings || [];
      }
      totalFixed += judged.fixed_count || 0;
      lastStatus = judged.status || "";
      lastDetail = judged.detail || "";
    } else {
      // 长图精准路由：优先用后端返回的 slice_row_ranges 定位标黄行所属切片，无该字段的历史表按比例回退
      const totalRows = Math.max(1, nextSheet.rows?.length || 1);
      const ranges =
        !isSplit && Array.isArray(nextQ.slice_row_ranges) && nextQ.slice_row_ranges.length > 0
          ? nextQ.slice_row_ranges
          : slices.map((_, idx) => ({
              slice_index: idx,
              start_row: Math.floor((idx * totalRows) / slices.length),
              end_row: Math.ceil(((idx + 1) * totalRows) / slices.length),
            }));

      const warnsBySlice = new Map<number, typeof warnings>();
      for (const w of nextSheet.warnings || []) {
        let matchedIdx = ranges.find((r) => w.row >= r.start_row && w.row < r.end_row)?.slice_index;
        if (matchedIdx === undefined) {
          matchedIdx = Math.min(slices.length - 1, Math.max(0, Math.floor((w.row / totalRows) * slices.length)));
        }
        const safeIdx = Math.min(slices.length - 1, Math.max(0, matchedIdx));
        const list = warnsBySlice.get(safeIdx) || [];
        list.push(w);
        warnsBySlice.set(safeIdx, list);
      }

      for (const [sIdx, sWarns] of warnsBySlice.entries()) {
        const sliceFile = slices[sIdx];
        if (!sliceFile || sWarns.length === 0) continue;
        const minR = Math.max(0, Math.min(...sWarns.map((w) => w.row)) - 2);
        const maxR = Math.min((nextSheet.rows?.length || 1) - 1, Math.max(...sWarns.map((w) => w.row)) + 2);
        const miniSheet = {
          name: nextSheet.name,
          headers: nextSheet.headers,
          col_types: nextSheet.col_types,
          rows: nextSheet.rows.slice(minR, maxR + 1).map((r) => [...r]),
          warnings: sWarns.map((w) => ({ row: w.row - minR, col: w.col, reason: w.reason })),
        };
        const judged = await judgeSliceConflicts({
          file: sliceFile,
          rawSheets: [miniSheet],
          quoteTitle: `${nextQ.quote_title || targetFile.name}#S${sIdx + 1}`,
        });
        lastStatus = judged.status || lastStatus;
        lastDetail = judged.detail || lastDetail;
        if (Array.isArray(judged.raw_sheets) && judged.raw_sheets[0]) {
          const updated = judged.raw_sheets[0] as { rows?: string[][]; warnings?: Array<{ row: number; col: number; reason: string }> };
          const remMiniWarnKeys = new Set((updated.warnings || []).map((w) => `${w.row}:${w.col}`));
          for (const origW of sWarns) {
            const relR = origW.row - minR;
            const key = `${relR}:${origW.col}`;
            if (!remMiniWarnKeys.has(key) && updated.rows?.[relR]?.[origW.col] !== undefined) {
              nextSheet.rows[origW.row][origW.col] = updated.rows[relR][origW.col];
              nextSheet.warnings = nextSheet.warnings.filter(
                (w) => !(w.row === origW.row && w.col === origW.col)
              );
              totalFixed++;
            }
          }
        }
      }
    }

    if (totalFixed > 0) {
      const remCnt = nextSheet.warnings?.length || 0;
      nextQ.notice = `${(nextQ.notice || "").replace(/\s*·\s*Hydrogen\s*定向补核修正\s*\d+\s*处/g, "")} · Hydrogen 定向补核修正 ${totalFixed} 处`;
      quotations.value = nextQuotations;
      ElMessage.success(
        remCnt > 0
          ? `Hydrogen 定向补核修正 ${totalFixed} 处，尚余 ${remCnt} 处待人工确认`
          : `Hydrogen 定向补核修正 ${totalFixed} 处，当前表格已全部校验通过！`
      );
    } else if (lastStatus === "rpd_exhausted") {
      ElMessage.warning("Hydrogen 今日免费额度已用完，请直接结合上方巡检条手动确认标黄格");
    } else if (lastStatus === "timeout" || lastStatus === "error") {
      ElMessage.warning(`Hydrogen 通道暂忙（${lastDetail || lastStatus}），可稍后再点补核或手动确认`);
    } else {
      ElMessage.info("Hydrogen 已完成看图复核，当前标黄格原图仍存歧义，已保持原状供人工确认");
    }
  } catch (err) {
    ElMessage.error(`补核标黄格失败：${extractApiError(err)}`);
  } finally {
    rejudgingQuoteIdx.value = null;
  }
}

async function rerunSingleImage(params: { itemIndex: number; quoteIdx?: number }) {
  if (extracting.value) return;
  const { itemIndex, quoteIdx } = params;

  // 1. 还原完整的同批原图数组，保证单张重跑绝不丢失其余原图
  const cachedBatch = latestLocalImageBatch.value;
  let snapshot: QueuedImage[] = [];
  if (
    lastBatchSnapshot.value.length > 0 &&
    lastBatchSnapshot.value[itemIndex] &&
    (!cachedBatch || !lastBatchJobUid.value || lastBatchJobUid.value === cachedBatch.jobUid)
  ) {
    snapshot = lastBatchSnapshot.value;
  } else if (cachedBatch && cachedBatch.files[itemIndex]) {
    snapshot = cachedBatch.files.map((entry) => {
      const f = checkpointEntryToFile(entry);
      const url = archivePreviewUrls.value[entry.name] || URL.createObjectURL(f);
      return { id: entry.id, file: f, previewUrl: url };
    });
  }

  const targetItem = snapshot[itemIndex];
  if (!targetItem) {
    ElMessage.warning("本地未找到该图的原图缓存，请重新上传原图");
    return;
  }

  const displayName =
    (quoteIdx !== undefined ? quotations.value[quoteIdx]?.quote_title : "") ||
    progressItems.value[itemIndex]?.quoteTitle ||
    cachedBatch?.itemQuoteTitles?.[itemIndex] ||
    targetItem.file.name;

  // 2. 轻量确认当前工作台识别参数（按用户选择直接沿用当前开关，少点一次操作）
  try {
    await ElMessageBox.confirm(
      `将使用当前工作台参数（${formatCurrentRerunParamsSummary()}）强制重新识别此图，并自动应用最新「机型字典」消歧。完成后将原位替换当前批次里的该表格并自动重打云端 .zip，确认立即重跑？`,
      `重跑「${displayName}」`,
      {
        confirmButtonText: "立即重跑此图",
        cancelButtonText: "取消",
        type: "info",
      }
    );
  } catch {
    return;
  }

  // 3. 构造完整 collected 与 progressItems（兼容刷新浏览器后直接从草稿/缓存触发单张重跑）
  const collected: Array<QuotationGroup | null> = new Array(snapshot.length).fill(null);
  for (let i = 0; i < snapshot.length; i++) {
    if (lastBatchCollected.value[i]) {
      collected[i] = lastBatchCollected.value[i];
    }
  }
  const usedQuoteIndices = new Set<number>();
  for (let i = 0; i < snapshot.length; i++) {
    if (collected[i]) continue;
    const exactAtI =
      i < quotations.value.length &&
      !usedQuoteIndices.has(i) &&
      quotations.value[i].source_filename === snapshot[i].file.name
        ? i
        : quotations.value.findIndex(
            (q, qIdx) => !usedQuoteIndices.has(qIdx) && q.source_filename === snapshot[i].file.name
          );
    if (exactAtI >= 0) {
      collected[i] = quotations.value[exactAtI];
      usedQuoteIndices.add(exactAtI);
    }
  }
  if (quoteIdx !== undefined && quotations.value[quoteIdx]) {
    collected[itemIndex] = quotations.value[quoteIdx];
  }

  const prevQuotation = collected[itemIndex];
  if (progressItems.value.length !== snapshot.length) {
    progressItems.value = snapshot.map((q, idx) => ({
      id: q.id,
      filename: q.file.name,
      quoteTitle: collected[idx]?.quote_title || cachedBatch?.itemQuoteTitles?.[idx] || "",
      status: collected[idx] || cachedBatch?.kind === "archive" ? "completed" : "pending",
      message: collected[idx]
        ? `已完成 (${collected[idx]!.merged_sheet.rows.length} 行 · 已存 B2)`
        : cachedBatch?.kind === "archive"
        ? "已完成 · 已存 B2"
        : "等待处理",
    }));
  }
  const prevProgressSnap = { ...progressItems.value[itemIndex] };
  progressItems.value[itemIndex].status = "pending";
  progressItems.value[itemIndex].message = "准备重新识别此图（强制清空旧切片缓存）...";

  // 若存在未完成断点，清除该图的旧切片缓存以强制全新识别
  if (activeCheckpointRef?.sliceProgress && activeCheckpointRef.sliceProgress[itemIndex]) {
    delete activeCheckpointRef.sliceProgress[itemIndex];
  }

  // 4. 续期原云端批次以原位覆盖；若原批次已被用户在转换记录中删除(404)，平稳降级为新建单图批次
  let effectiveJobUid = activeEditorJobUid.value || lastBatchJobUid.value || cachedBatch?.jobUid || "";
  let backendItemIndexMap: Record<number, number> | undefined = undefined;
  let fallbackNewJob = false;
  try {
    if (effectiveJobUid) {
      await resumeBatchJob(effectiveJobUid, clientSessionId);
    } else {
      fallbackNewJob = true;
    }
  } catch (err) {
    if (axios.isAxiosError(err) && err.response?.status === 404) {
      fallbackNewJob = true;
    } else {
      progressItems.value[itemIndex] = prevProgressSnap;
      ElMessage.error(extractApiError(err));
      return;
    }
  }

  if (fallbackNewJob) {
    try {
      const created = await createBatchJob({
        title: displayName.replace(/\.[^.]+$/, "") || "单图重跑",
        mode: mode.value,
        outputMode: outputMode.value,
        mergePerImage: mergePerImage.value,
        totalItems: 1,
        clientId: clientSessionId,
      });
      effectiveJobUid = created.job_uid;
      backendItemIndexMap = { [itemIndex]: 0 };
    } catch (err) {
      progressItems.value[itemIndex] = prevProgressSnap;
      ElMessage.error(extractApiError(err));
      return;
    }
  }

  extracting.value = true;
  rerunningQuoteIdx.value = quoteIdx ?? null;
  stopRequested.value = false;
  networkPaused.value = false;
  autoRescuing.value = false;

  batchAbortController = new AbortController();
  const signal = batchAbortController.signal;

  activeKeepAlive?.release();
  activeKeepAlive = await acquireBatchKeepAlive();

  stopHeartbeat();
  heartbeatTimer = window.setInterval(() => {
    sendJobHeartbeat(effectiveJobUid, clientSessionId).catch(() => {});
  }, 20000);

  try {
    await runBatchIndices(effectiveJobUid, snapshot, collected, [itemIndex], signal, {
      isSingleRerun: true,
      backendItemIndexMap,
    });

    try {
      await finalizeJobWithRetry(effectiveJobUid);
    } catch {
      // 网络瞬断时不阻断前端已更新结果展示
    }

    const updatedQuotation = collected[itemIndex];
    const currentProgress = progressItems.value[itemIndex] as ProgressEntry | undefined;
    if (currentProgress?.status === "completed" && updatedQuotation) {
      lastBatchSnapshot.value = snapshot;
      lastBatchCollected.value = collected;
      if (!fallbackNewJob) {
        lastBatchJobUid.value = effectiveJobUid;
        activeEditorJobUid.value = effectiveJobUid;
      }

      // 原位更新工作台表格列表，不丢失同批其他表格
      const nonNullCollected = collected.filter((x): x is QuotationGroup => x !== null);
      if (quoteIdx !== undefined && quotations.value[quoteIdx] && nonNullCollected.length < quotations.value.length) {
        quotations.value = quotations.value.map((q, idx) => (idx === quoteIdx ? updatedQuotation : q));
      } else if (nonNullCollected.length > 0) {
        quotations.value = nonNullCollected;
      }

      // 同步刷新最近一批本地缓存元数据（完整保留全部原图）
      if (recentBatchArchive.value && (!fallbackNewJob || recentBatchArchive.value.files.length === snapshot.length)) {
        const nextTitles = [...(recentBatchArchive.value.itemQuoteTitles || [])];
        nextTitles[itemIndex] = updatedQuotation.quote_title;
        const nextArchive: RecentBatchArchive = {
          ...recentBatchArchive.value,
          itemQuoteTitles: nextTitles,
          updatedAt: Date.now(),
        };
        await saveRecentBatchArchive(nextArchive);
        recentBatchArchive.value = nextArchive;
      } else if (activeCheckpointRef) {
        await persistActiveCheckpoint(false);
      }

      ElMessage.success(
        fallbackNewJob
          ? `「${updatedQuotation.quote_title}」已重跑完成并归档为新记录`
          : `「${updatedQuotation.quote_title}」已重跑完成并原位更新（云端表格与 .zip 已同步刷新）`
      );
    } else {
      // 失败或手动取消时严保旧表格不受破坏
      if (prevQuotation) {
        collected[itemIndex] = prevQuotation;
      }
      const errDetail = progressItems.value[itemIndex]?.message || "已取消";
      if (prevProgressSnap.status === "completed") {
        progressItems.value[itemIndex] = {
          ...prevProgressSnap,
          message: `上次重跑未完成（${errDetail}），已保留原成品`,
        };
      }
      ElMessage.warning(`单张重跑未完成（${errDetail}），原表格内容已完整保留`);
    }
  } catch (err) {
    if (prevQuotation) {
      collected[itemIndex] = prevQuotation;
    }
    if (!isRequestCanceledError(err)) {
      ElMessage.error(extractApiError(err));
    }
  } finally {
    stopHeartbeat();
    activeKeepAlive?.release();
    activeKeepAlive = null;
    batchAbortController = null;
    extracting.value = false;
    rerunningQuoteIdx.value = null;
    stopRequested.value = false;
    networkPaused.value = false;
    autoRescuing.value = false;
    checkOtherActiveJobs();
  }
}

async function reloadRecentBatchToQueue() {
  if (extracting.value) return;
  const batch = latestLocalImageBatch.value;
  if (!batch || batch.files.length === 0) {
    ElMessage.info("本地暂无最近一批原图缓存");
    return;
  }

  if (queue.value.length > 0) {
    try {
      await ElMessageBox.confirm(
        `当前待处理队列已有 ${queue.value.length} 张图片，是否替换为最近一批「${batch.title}」的 ${batch.files.length} 张原图？`,
        "装回最近一批原图",
        {
          confirmButtonText: "替换装回队列",
          cancelButtonText: "取消",
          type: "info",
        }
      );
    } catch {
      return;
    }
  }

  clearQueue();
  const files = batch.files.map((entry) => checkpointEntryToFile(entry));
  enqueueFiles(files);
  activeTab.value = "workspace";
  ElMessage.success(`已装回最近一批 ${files.length} 张原图到上传队列，可增删图片或改参数后点击「开始提取并归档」`);
  await nextTick();
  uploaderAnchorRef.value?.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function confirmClearRecentArchive() {
  if (extracting.value || !recentBatchArchive.value) return;
  const count = recentBatchArchive.value.files.length;
  const sizeText = formatSize(recentBatchArchive.value.totalBytes);
  try {
    await ElMessageBox.confirm(
      `将删除浏览器本地缓存的最近一批 ${count} 张原图（约 ${sizeText}），删除后不可再对这批图点「重跑此图」或「装回队列」，不影响云端已保存的表格和 .zip。确认释放？`,
      "释放本地原图缓存",
      {
        confirmButtonText: "确认释放",
        cancelButtonText: "取消",
        type: "warning",
      }
    );
  } catch {
    return;
  }

  await clearRecentBatchArchive();
  recentBatchArchive.value = null;
  lastBatchSnapshot.value = [];
  rebuildArchivePreviewUrls();
  ElMessage.success(`已释放本地原图缓存（${count} 张 · ${sizeText}）`);
}

async function downloadLastJobPackage() {
  if (!lastBatchJobUid.value) return;
  await downloadStoredArtifact(
    lastBatchJobUid.value,
    undefined,
    quotations.value.length > 1 ? "报价单批量打包.zip" : `${quotations.value[0]?.quote_title || "报价单"}.xlsx`
  );
}

function clearDraft() {
  quotations.value = [];
  activeEditorJobUid.value = "";
}

async function loadHistory() {
  loadingHistory.value = true;
  try {
    const [jobs, records, stats] = await Promise.all([
      fetchBatchJobs(),
      fetchHistory(),
      fetchStorageStats().catch(() => null),
    ]);
    batchJobs.value = jobs;
    historyList.value = records;
    if (stats) storageStats.value = stats;
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    loadingHistory.value = false;
  }
}

async function downloadStoredArtifact(jobUid: string, itemId: number | undefined, fallbackName: string) {
  const key = itemId !== undefined ? `${jobUid}-${itemId}` : jobUid;
  downloadingKey.value = key;
  try {
    const dlName = await downloadJobArtifact({ jobUid, itemId, fallbackFilename: fallbackName });
    ElMessage.success(`已从对象存储下载：${dlName}`);
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    downloadingKey.value = "";
  }
}

async function restoreJobToEditor(jobUid: string) {
  loadingJobUid.value = jobUid;
  try {
    const data = await loadJobIntoEditor(jobUid);
    activeEditorJobUid.value = jobUid;
    lastBatchJobUid.value = jobUid;
    mergePerImage.value = data.merge_per_image;
    outputMode.value = data.output_mode;
    quotations.value = data.quotations;
    activeTab.value = "workspace";
    ElMessage.success(`已载入 ${data.quotations.length} 份报价单到编辑工作台`);
    await nextTick();
    editorAnchorRef.value?.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    loadingJobUid.value = "";
  }
}

async function removeBatchJob(jobUid: string) {
  try {
    const res = await deleteBatchJob(jobUid);
    batchJobs.value = batchJobs.value.filter((j) => j.job_uid !== jobUid);
    const freedInfo =
      res.deleted_files && res.deleted_files > 0
        ? `，已同步释放 ${res.deleted_files} 个云端文件 (${formatSize(res.freed_bytes || 0)})`
        : "";
    ElMessage.success(`批次记录已删除${freedInfo}`);
    if (res.storage_warning) {
      ElMessage.warning(`云端清理提醒：${res.storage_warning}`);
    }
    fetchStorageStats()
      .then((s) => (storageStats.value = s))
      .catch(() => {});
  } catch (err) {
    ElMessage.error(extractApiError(err));
  }
}

async function confirmClearAllRecords() {
  try {
    await ElMessageBox.confirm(
      "此操作将一次性删除全部批次任务、单张调用明细，并彻底物理删除 Backblaze B2 存储桶中的所有存档文件与历史版本（不可恢复），确认继续？",
      "一键清空全部记录并释放空间",
      {
        confirmButtonText: "确认全部清空",
        cancelButtonText: "取消",
        type: "warning",
      }
    );
  } catch {
    return;
  }

  clearingAll.value = true;
  try {
    const res = await clearAllRecords();
    batchJobs.value = [];
    historyList.value = [];
    ElMessage.success(
      `已清空 ${res.deleted_jobs} 个批次、${res.deleted_records} 条明细，并释放 ${res.deleted_files} 个云端文件版本（${formatSize(res.freed_bytes)}）`
    );
    if (res.storage_warning) {
      ElMessage.warning(`云端清理提醒：${res.storage_warning}`);
    }
    storageStats.value = await fetchStorageStats().catch(() => null);
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    clearingAll.value = false;
  }
}

async function confirmPurgeB2() {
  try {
    await ElMessageBox.confirm(
      "将扫描并彻底删除 Backblaze B2 存储桶中的所有文件及历史隐藏版本（用于清理残留占用、清零 10GB 免费空间），保留文字明细列表，确认执行？",
      "一键释放 Backblaze B2 空间",
      {
        confirmButtonText: "立即释放空间",
        cancelButtonText: "取消",
        type: "warning",
      }
    );
  } catch {
    return;
  }

  purgingB2.value = true;
  try {
    const res = await purgeB2Storage();
    ElMessage.success(`Backblaze B2 已清理完成：删除 ${res.deleted_files} 个文件版本，释放 ${formatSize(res.freed_bytes)}`);
    await loadHistory();
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    purgingB2.value = false;
  }
}

async function removeHistory(id: number) {
  try {
    await deleteHistoryRecord(id);
    historyList.value = historyList.value.filter((item) => item.id !== id);
    ElMessage.success("记录已删除");
  } catch (err) {
    ElMessage.error(extractApiError(err));
  }
}

function openHistoryTab() {
  activeTab.value = "history";
  loadHistory();
}

async function loadWorkspaceBootstrap() {
  const savedDraft = localStorage.getItem(DRAFT_STORAGE_KEY);
  if (savedDraft) {
    try {
      const parsed = JSON.parse(savedDraft);
      if (Array.isArray(parsed?.quotations) && parsed.quotations.length > 0) {
        activeEditorJobUid.value = typeof parsed.jobUid === "string" ? parsed.jobUid : "";
        if (activeEditorJobUid.value) {
          lastBatchJobUid.value = activeEditorJobUid.value;
        }
        mergePerImage.value = Boolean(parsed.mergePerImage ?? true);
        quotations.value = parsed.quotations;
      }
    } catch {
      localStorage.removeItem(DRAFT_STORAGE_KEY);
    }
  }

  try {
    const [health, quota] = await Promise.all([fetchHealth(), fetchQuota()]);
    geminiConfigured.value = Boolean(health.gemini_configured);
    b2Configured.value = Boolean(health.b2_configured);
    if (health.model) activeModel.value = health.model;
    quotaRemaining.value = quota.remaining;
    quotaLimit.value = quota.daily_limit;
    quotaUsed.value = quota.used_count;
    quotaUnlimited.value = Boolean(quota.unlimited || quota.daily_limit <= 0);
    if (typeof quota.gemini_key_count === "number" && quota.gemini_key_count >= 1) {
      geminiKeyCount.value = quota.gemini_key_count;
    }
    if (typeof quota.model_dict_count === "number") {
      modelDictCount.value = quota.model_dict_count;
    }
  } catch {
    // 后端未启动或未授权时保持界面可用
  }

  if (activeTab.value === "history") {
    loadHistory();
  }
  await Promise.all([refreshPendingCheckpoint(), refreshRecentBatchArchive()]);
}

function openQuotaDialog() {
  quotaFormUnlimited.value = quotaUnlimited.value;
  quotaFormLimit.value = quotaLimit.value > 0 ? quotaLimit.value : 200;
  quotaDialogVisible.value = true;
}

async function handleSaveQuotaConfig() {
  savingQuota.value = true;
  try {
    const updated = await updateQuotaConfig({
      unlimited: quotaFormUnlimited.value,
      dailyLimit: quotaFormUnlimited.value ? 0 : Math.max(1, Math.round(quotaFormLimit.value || 50)),
    });
    quotaRemaining.value = updated.remaining;
    quotaLimit.value = updated.daily_limit;
    quotaUsed.value = updated.used_count;
    quotaUnlimited.value = Boolean(updated.unlimited || updated.daily_limit <= 0);
    quotaDialogVisible.value = false;
    ElMessage.success(quotaUnlimited.value ? "已切换为不限次模式并持久保存" : `每日额度已更新为 ${quotaLimit.value} 次并持久保存`);
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    savingQuota.value = false;
  }
}

async function handleResetQuotaUsed() {
  savingQuota.value = true;
  try {
    const updated = await updateQuotaConfig({ resetUsed: true });
    quotaRemaining.value = updated.remaining;
    quotaLimit.value = updated.daily_limit;
    quotaUsed.value = updated.used_count;
    quotaUnlimited.value = Boolean(updated.unlimited || updated.daily_limit <= 0);
    ElMessage.success("今日已用次数已重置为 0");
  } catch (err) {
    ElMessage.error(extractApiError(err));
  } finally {
    savingQuota.value = false;
  }
}

async function handleLogin() {
  if (!loginUsername.value.trim() || !loginPassword.value || loggingIn.value) return;
  loggingIn.value = true;
  loginError.value = "";
  try {
    const res = await loginWithPassword(loginUsername.value.trim(), loginPassword.value);
    authenticated.value = true;
    currentUsername.value = res.username;
    loginPassword.value = "";
    ElMessage.success(`欢迎回来，${res.username}`);
    await loadWorkspaceBootstrap();
    startActiveJobsPolling();
  } catch (err) {
    loginError.value = extractApiError(err);
  } finally {
    loggingIn.value = false;
  }
}

async function handleLogout() {
  if (extracting.value) {
    try {
      await ElMessageBox.confirm("当前仍有识别任务正在运行，退出登录将中断剩余图片处理，确定退出吗？", "任务运行中", {
        confirmButtonText: "强制退出",
        cancelButtonText: "取消",
        type: "warning",
      });
    } catch {
      return;
    }
  }
  stopHeartbeat();
  stopActiveJobsPolling();
  otherActiveJobs.value = [];
  clearStoredAuthToken();
  authenticated.value = false;
  currentUsername.value = "";
  quotations.value = [];
  activeEditorJobUid.value = "";
  lastBatchJobUid.value = "";
  batchJobs.value = [];
  historyList.value = [];
  storageStats.value = null;
  progressItems.value = [];
  pendingCheckpoint.value = null;
  recentBatchArchive.value = null;
  lastBatchSnapshot.value = [];
  lastBatchCollected.value = [];
  revokeArchivePreviewUrls();
  clearQueue();
  clearRecentBatchArchive().catch(() => {});
  localStorage.removeItem(DRAFT_STORAGE_KEY);
  ElMessage.info("已安全退出登录并清理本地草稿与原图缓存");
}

const commandItems = computed<CommandItem[]>(() => [
  {
    id: "sample-multi",
    label: "试玩示例：多图报价单批量打包",
    hint: "同时载入库存表与财务表两张图片测试批量打包 .zip",
    tag: "示例",
    action: () => {
      activeTab.value = "workspace";
      loadSampleImages(["sample-inventory-table.png", "sample-finance-report.png"]);
    },
  },
  {
    id: "theme-aurora",
    label: "切换主题：🌸 霞光毛玻璃",
    hint: "柔和暖粉流光浅色工作台",
    tag: "主题",
    action: () => (theme.value = "aurora"),
  },
  {
    id: "theme-nebula",
    label: "切换主题：🌌 星云毛玻璃",
    hint: "深邃宇宙蓝紫夜间护眼主题",
    tag: "主题",
    action: () => (theme.value = "nebula"),
  },
  {
    id: "theme-editorial",
    label: "切换主题：🏛️ 先锋杂志风",
    hint: "瑞士建筑网格高锐度极简风格",
    tag: "主题",
    action: () => (theme.value = "editorial"),
  },
  {
    id: "toggle-glass",
    label: glass.value ? "关闭背景模糊滤镜 (性能模式)" : "开启背景毛玻璃滤镜",
    hint: "低配核显或远程桌面可一键降级提升帧率",
    tag: "性能",
    action: () => (glass.value = !glass.value),
  },
  {
    id: "go-history",
    label: "查看转换记录与 B2 下载",
    hint: "下载云端已完成的 .xlsx / .zip 或重新载入编辑",
    tag: "导航",
    action: () => openHistoryTab(),
  },
]);

const guideSteps = [
  { title: "拖入或 Ctrl+V 粘贴图片", desc: "支持一次选入最多 20 张图片，超长报价单与长表格自动 1:1 沿横线智能找缝切片并附带单行表头视觉锚定。" },
  { title: "智能区分报价单与通用表", desc: "默认「智能自动」模式：手机/平板报价单自动展开合并格并套用苹果绿样式；财务/发票/库存表自动保护合计行与货币千分位，套用商务灰蓝风格。" },
  { title: "分片并发容错 + 自动存 B2", desc: "长图每段独立计时与最多 3 轮自动重试，无总时长截断；成品单表 .xlsx 与整批 .zip 自动归档至 Backblaze B2。" },
  { title: "自由控额度与一键清空间", desc: "工作台可直接自定义每日额度或切换不限次；转换记录页支持一键清空全部记录并物理清理 B2 历史版本。" },
];

const faqs = [
  {
    q: "超长报价单识别超过 1 分钟会超时跳过吗？",
    a: "不会。超长图会被自动切分为多段（最多 30 段），每一小段独立请求计时并带最多 3 轮前端重试与跨模型切换兜底，整张图无论耗时 60 秒还是 120 秒都会完整拼合输出。",
  },
  {
    q: "如何自定义今日免费额度或关闭次数限制？",
    a: "在工作台右侧「今日剩余免费额度」条上点击「设置」，可自由输入每日上限、一键切换「不限次模式」或「重置今日已用次数」，保存后会持久化到数据库并持续对后续日期生效。",
  },
  {
    q: "财务报表、发票明细、库存单等非报价单图片适用吗？",
    a: "适用。保持默认「智能自动」或手动切到「通用表」模式，系统会自动跳过报价单专属规则，完整保留合计/小计行、货币符号与千分位格式（如 ¥#,##0.00），遇到一图多结构表还会自动拆成独立 Sheet。",
  },
  {
    q: "怎么释放 Backblaze B2 免费 10GB 存储空间？",
    a: "在「转换记录」页面点击单条记录的「删除并释放」，或点击右上角「一键清空全部记录 / 一键释放 B2 空间」，即可同步物理删除 B2 中的所有文件及历史隐藏版本。",
  },
];

onMounted(async () => {
  setUnauthorizedHandler(() => {
    if (authRequired.value) {
      authenticated.value = false;
      currentUsername.value = "";
      ElMessage.warning("登录状态已失效，请重新登录");
    }
  });

  try {
    const status = await fetchAuthStatus();
    authRequired.value = status.auth_required;
    authConfigured.value = status.auth_configured;
    authenticated.value = status.authenticated;
    currentUsername.value = status.username || "";
  } catch {
    authRequired.value = false;
    authenticated.value = true;
  } finally {
    authChecking.value = false;
  }

  if (!authRequired.value || authenticated.value) {
    await loadWorkspaceBootstrap();
    startActiveJobsPolling();
  }
});

onBeforeUnmount(() => {
  batchAbortController?.abort();
  activeKeepAlive?.release();
  activeKeepAlive = null;
  stopHeartbeat();
  stopActiveJobsPolling();
  revokeArchivePreviewUrls();
});
</script>
