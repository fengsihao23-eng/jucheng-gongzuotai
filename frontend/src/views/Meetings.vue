<template>
  <div class="jc-page meetings-hub">
    <PageHeader
      eyebrow="公共 · 会议决策工作流"
      title="共享会议库"
      desc="现场录音自动存云端与流式转写、AI 深度分析整理、可交互方案白板双向联动、人工审核驳回及一键归档到任务、项目、知识库与运营模块。"
    >
      <el-button type="primary" @click="openStudio('record')">● 开始现场录音</el-button>
      <el-button @click="anarlogOpen = true">Anarlog 同步</el-button>
      <el-button @click="openStudio('upload')">上传录音 / 新建</el-button>
    </PageHeader>

    <!-- 顶部全流程 KPI 状态筛选栏 -->
    <div class="kpi-strip">
      <button
        v-for="pill in kpiPills"
        :key="pill.key"
        type="button"
        class="kpi-chip"
        :class="{ active: activeFilter === pill.key }"
        @click="selectFilter(pill.key)"
      >
        <span class="kpi-label">{{ pill.label }}</span>
        <strong class="kpi-val jc-num">{{ pill.count }}</strong>
      </button>
    </div>

    <!-- 主工作区：左侧精选会议目录 + 右侧高端工作台 -->
    <div class="hub-grid">
      <!-- 左侧会议目录 -->
      <section class="jc-card list-col" v-loading="loading">
        <div class="list-head">
          <el-input v-model="query" size="small" clearable placeholder="搜索标题、摘要、标签或发起人…" @keyup.enter="load" @clear="load" />
          <div class="list-head-row">
            <el-select v-model="sourceFilter" size="small" style="flex: 1" @change="load">
              <el-option label="全部来源" value="" />
              <el-option label="工作台录音/录入" value="workbench" />
              <el-option label="Anarlog 同步" value="anarlog" />
            </el-select>
            <el-button size="small" @click="load">刷新</el-button>
          </div>
        </div>

        <div class="list-scroll">
          <el-empty v-if="!rows.length && !loading" description="暂无符合条件的会议记录" :image-size="68" />
          <button
            v-for="row in rows"
            :key="row.id"
            type="button"
            class="m-card"
            :class="[`st-${row.review_status || 'draft'}`, { active: selected?.id === row.id }]"
            @click="selectMeeting(row)"
            @contextmenu="meetingMenu($event, row)"
          >
            <div class="m-card-top">
              <strong class="m-title">{{ row.title }}</strong>
              <span class="jc-pill" :class="statusPillClass(row.review_status)">{{ statusLabel(row.review_status) }}</span>
            </div>
            <div class="m-meta jc-small jc-muted">
              <span>{{ fmtDateTime(row.started_at) }}</span>
              <span>·</span>
              <span>{{ sourceLabel(row.source) }}</span>
              <span v-if="row.duration_seconds">· {{ fmtDuration(row.duration_seconds) }}</span>
            </div>
            <p class="m-snippet">{{ row.executive_conclusion || row.summary || row.transcript?.slice(0, 90) || '等待录音或补充内容…' }}</p>
            <div class="m-foot">
              <span class="foot-tag">{{ visibilityLabel(row.visibility) }}</span>
              <span v-if="row.owner_name" class="foot-tag">{{ row.owner_name }}</span>
              <span v-if="row.decisions?.length" class="foot-tag up">{{ row.decisions.length }} 决策</span>
              <span v-if="row.action_items?.length" class="foot-tag brand">{{ row.action_items.length }} 行动项</span>
              <span v-if="row.archive_records?.length" class="foot-tag arch">已归档 {{ row.archive_records.length }}</span>
            </div>
          </button>
        </div>
      </section>

      <!-- 右侧会议工作台 -->
      <section v-if="selected" class="detail-col">
        <!-- 1. 六步可视化工作流管线 -->
        <div class="jc-card pipeline-bar">
          <button
            v-for="(step, idx) in workflowSteps"
            :key="step.key"
            type="button"
            class="pipe-step"
            :class="{ done: step.done, current: step.current }"
            @click="jumpToStep(step.key)"
          >
            <span class="pipe-num jc-num">{{ step.done ? '✓' : idx + 1 }}</span>
            <span class="pipe-text">
              <b>{{ step.title }}</b>
              <small>{{ step.sub }}</small>
            </span>
          </button>
        </div>

        <!-- 2. 实时云端转写 / 录音恢复横幅 -->
        <div v-if="isTranscribing" class="jc-card transcribing-banner">
          <div class="tr-head">
            <div>
              <strong>云端后台正在流式转写音频</strong>
              <span class="jc-small jc-muted" style="margin-left: 8px">{{ selected.transcription?.message || '正在处理中…' }}</span>
            </div>
            <span class="jc-num" style="font-weight: 600; color: var(--jc-brand)">{{ selected.transcription?.progress || 10 }}%</span>
          </div>
          <el-progress :percentage="Math.min(100, Math.max(5, selected.transcription?.progress || 10))" :show-text="false" :stroke-width="6" />
        </div>

        <el-alert
          v-else-if="selected.transcription?.status === 'failed'"
          type="warning"
          show-icon
          :closable="false"
          :title="`音频转写未完成：${selected.transcription?.message || '请重试'}`"
        >
          <template #default>
            <el-button v-if="selected.can_edit" size="small" type="primary" plain :loading="retranscribing" @click="triggerRetranscribe" style="margin-top: 6px">
              重新转写云端录音
            </el-button>
          </template>
        </el-alert>

        <el-alert
          v-if="selected.recording_session && selected.can_edit"
          type="info"
          show-icon
          :closable="false"
          :title="`检测到云端暂存的未合并录音（已保存 ${selected.recording_session.chunks_count} 片）`"
        >
          <template #default>
            <el-button size="small" type="primary" :loading="recovering" @click="recoverCloudChunks" style="margin-top: 6px">
              一键恢复并转写云端录音
            </el-button>
          </template>
        </el-alert>

        <!-- 3. 高端产品风格管理层结论英雄卡 -->
        <div class="jc-card hero-card">
          <div class="hero-top">
            <div class="hero-title-wrap">
              <div class="hero-badges">
                <span class="jc-pill" :class="statusPillClass(selected.review_status)">{{ statusLabel(selected.review_status) }}</span>
                <span class="jc-pill">{{ sourceLabel(selected.source) }}</span>
                <span class="jc-pill">{{ visibilityLabel(selected.visibility) }}</span>
                <span class="jc-small jc-muted">发起人：{{ selected.owner_name || '-' }}</span>
                <span class="jc-small jc-muted">· {{ fmtDateTime(selected.started_at) }}</span>
                <span v-if="selected.duration_seconds" class="jc-small jc-muted">· 时长 {{ fmtDuration(selected.duration_seconds) }}</span>
                <span class="jc-small jc-muted jc-num">· v{{ selected.revision }}</span>
              </div>
              <h2 class="hero-title">{{ selected.title }}</h2>
            </div>

            <div class="hero-actions">
              <el-button v-if="selected.can_edit" type="primary" :loading="analyzing" @click="runAnalyze">
                AI 深度整理
              </el-button>
              <el-button v-if="selected.can_edit" @click="openEditDialog">编辑内容</el-button>
              <el-button v-if="selected.can_edit" @click="openStudio('record', selected)">补充录音</el-button>
              <el-button plain @click="tab = 'whiteboard'">方案白板</el-button>
              <el-button
                :type="['approved', 'archived'].includes(selected.review_status) ? 'success' : 'warning'"
                plain
                @click="tab = 'review'"
              >
                {{ ['approved', 'archived'].includes(selected.review_status) ? '一键归档' : '审核把关' }}
              </el-button>
            </div>
          </div>

          <!-- 一句话核心结论高亮 -->
          <div v-if="selected.executive_conclusion" class="conclusion-box">
            <div class="conclusion-label">核心结论 · EXECUTIVE CONCLUSION</div>
            <div class="conclusion-text">{{ selected.executive_conclusion }}</div>
          </div>

          <div v-if="selected.keywords?.length" class="kw-row">
            <span v-for="(kw, i) in selected.keywords" :key="i" class="kw-tag"># {{ kw }}</span>
          </div>
        </div>

        <!-- 4. 四大工作流视图 Tabs -->
        <div class="jc-card tabs-card">
          <el-tabs v-model="tab" class="hub-tabs">
            <!-- TAB 1: 总览 · 输入、输出与结论 -->
            <el-tab-pane label="总览 · 输入与结论" name="overview">
              <div class="overview-stack">
                <!-- A. 会议输入区 -->
                <div class="section-block">
                  <div class="sec-hd">
                    <div>
                      <div class="jc-eyebrow">INPUT · 会议输入素材</div>
                      <h3>录音回放与关键原话依据</h3>
                    </div>
                    <div class="sec-tools">
                      <el-button v-if="selected.can_edit && selected.audio" size="small" :loading="retranscribing" @click="triggerRetranscribe">重新转写</el-button>
                      <el-button size="small" link type="primary" @click="tab = 'transcript'">查看完整时间轴转写 →</el-button>
                    </div>
                  </div>

                  <MeetingAudioPlayer
                    v-if="selected.audio"
                    ref="overviewPlayer"
                    :meeting-id="selected.id"
                    :audio="selected.audio"
                    :duration-hint="selected.duration_seconds"
                  />
                  <div v-else class="empty-inline">
                    <span>当前会议尚未上传云端录音。</span>
                    <el-button v-if="selected.can_edit" size="small" type="primary" plain @click="openStudio('record', selected)">录制或上传录音</el-button>
                  </div>

                  <div v-if="selected.input_highlights?.length || selected.metadata?.bookmarks?.length" class="evidence-grid">
                    <div v-for="(hl, i) in selected.input_highlights" :key="'hl-' + i" class="evidence-card">
                      <div class="ev-top">
                        <strong>{{ hl.title || `关键输入 #${i + 1}` }}</strong>
                        <button v-if="hl.evidence_ref" type="button" class="ev-jump" @click="jumpToSegment(hl.evidence_ref)">定位原话 ↗</button>
                      </div>
                      <p class="ev-quote">“{{ hl.quote || hl.content || hl.text }}”</p>
                    </div>
                    <div v-for="(bm, i) in (selected.metadata?.bookmarks || [])" :key="'bm-' + i" class="evidence-card bookmark">
                      <div class="ev-top">
                        <strong>现场打点 · {{ bm.time_label }}</strong>
                        <button type="button" class="ev-jump" @click="seekAudioSeconds(bm.time_seconds)">试听该点 ▶</button>
                      </div>
                      <p class="ev-quote">{{ bm.note }}</p>
                    </div>
                  </div>
                </div>

                <!-- B. AI 分析输出与结构化结论 -->
                <div class="section-block">
                  <div class="sec-hd">
                    <div>
                      <div class="jc-eyebrow">OUTPUT · AI 分析与结构化结论</div>
                      <h3>执行摘要、方案洞察、核心决策与风险预警</h3>
                    </div>
                    <el-button v-if="selected.can_edit" size="small" plain @click="openEditDialog">人工修订</el-button>
                  </div>

                  <div class="summary-grid">
                    <div class="summary-paper">
                      <div class="sub-cap">结构化会议摘要</div>
                      <div class="summary-body">{{ selected.summary || '尚未生成会议摘要，请点击上方「AI 深度整理」或手动编辑。' }}</div>

                      <div v-if="selected.insights?.length" class="insights-wrap">
                        <div class="sub-cap">AI 方案洞察与路径建议</div>
                        <div class="insight-list">
                          <div v-for="(ins, idx) in selected.insights" :key="idx" class="insight-item">
                            <strong>{{ ins.title || `洞察 #${idx + 1}` }}</strong>
                            <p>{{ ins.detail || ins.content || ins }}</p>
                          </div>
                        </div>
                      </div>
                    </div>

                    <div class="dr-col">
                      <!-- 核心决策 -->
                      <div class="dr-box">
                        <div class="dr-hd">
                          <span>核心决策 ({{ selected.decisions?.length || 0 }})</span>
                          <el-button v-if="selected.can_edit" size="small" link type="primary" @click="tab = 'whiteboard'">白板联动编排</el-button>
                        </div>
                        <div v-if="!selected.decisions?.length" class="jc-small jc-muted">暂无决策记录</div>
                        <div v-else class="dr-list">
                          <div v-for="dec in selected.decisions" :key="dec.id" class="dec-card">
                            <div class="dec-top">
                              <strong>{{ dec.title }}</strong>
                              <span class="jc-pill" :class="dec.status === 'confirmed' ? 'up' : 'brand'">
                                {{ dec.status === 'confirmed' ? '已确认' : '待审定' }}
                              </span>
                            </div>
                            <p v-if="dec.detail" class="dec-detail">{{ dec.detail }}</p>
                            <div class="dec-meta jc-small jc-muted">
                              <span v-if="dec.owner">责任人：{{ dec.owner }}</span>
                              <button v-if="dec.evidence_ref" type="button" class="ev-jump" @click="jumpToSegment(dec.evidence_ref)">原话溯源 ↗</button>
                            </div>
                          </div>
                        </div>
                      </div>

                      <!-- 风险与阻塞 -->
                      <div class="dr-box risk">
                        <div class="dr-hd">
                          <span>风险与阻塞预警 ({{ selected.risks?.length || 0 }})</span>
                        </div>
                        <div v-if="!selected.risks?.length" class="jc-small jc-muted">未识别明显风险阻塞</div>
                        <div v-else class="dr-list">
                          <div v-for="rk in selected.risks" :key="rk.id" class="risk-card">
                            <div class="dec-top">
                              <strong>{{ rk.title }}</strong>
                              <span class="jc-pill" :class="rk.severity === 'high' ? 'down' : 'warn'">
                                {{ { high: '高风险', medium: '中风险', low: '低风险' }[rk.severity] || '中风险' }}
                              </span>
                            </div>
                            <p v-if="rk.mitigation" class="dec-detail">应对建议：{{ rk.mitigation }}</p>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>

                <!-- C. 行动项清单（支持直接行内编辑与增删） -->
                <div class="section-block">
                  <div class="sec-hd">
                    <div>
                      <div class="jc-eyebrow">ACTIONS · 可归档行动项清单</div>
                      <h3>责任人、截止日期与目标业务模块（与方案白板双向同步）</h3>
                    </div>
                    <div class="sec-tools" v-if="selected.can_edit">
                      <el-button size="small" @click="addActionInline">+ 新增行动项</el-button>
                      <el-button v-if="actionsDirty" size="small" type="primary" :loading="savingInline" @click="saveActionsInline">保存行动项并同步白板</el-button>
                    </div>
                  </div>

                  <el-empty v-if="!editableActions.length" description="暂无行动项，可运行 AI 整理、手动新增或在白板中添加" :image-size="56" />
                  <div v-else class="action-table-wrap">
                    <table class="action-table">
                      <thead>
                        <tr>
                          <th style="width: 32%">行动事项</th>
                          <th style="width: 16%">责任人</th>
                          <th style="width: 15%">截止日期</th>
                          <th style="width: 11%">优先级</th>
                          <th style="width: 14%">归档目标</th>
                          <th style="width: 12%">状态 / 操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="(item, idx) in editableActions" :key="item.id || idx">
                          <td>
                            <el-input v-if="selected.can_edit" v-model="item.title" size="small" @input="actionsDirty = true" />
                            <b v-else>{{ item.title }}</b>
                          </td>
                          <td>
                            <el-select
                              v-if="selected.can_edit"
                              v-model="item.owner_id"
                              size="small"
                              filterable
                              clearable
                              placeholder="选择成员"
                              style="width: 100%"
                              @change="onActionOwnerChange(item)"
                            >
                              <el-option v-for="u in users" :key="u.id" :value="u.id" :label="u.name" />
                            </el-select>
                            <span v-else>{{ item.owner || '-' }}</span>
                          </td>
                          <td>
                            <el-date-picker
                              v-if="selected.can_edit"
                              v-model="item.due_date"
                              type="date"
                              size="small"
                              value-format="YYYY-MM-DD"
                              style="width: 100%"
                              @change="actionsDirty = true"
                            />
                            <span v-else class="jc-num">{{ item.due_date || '-' }}</span>
                          </td>
                          <td>
                            <el-select v-if="selected.can_edit" v-model="item.priority" size="small" style="width: 100%" @change="actionsDirty = true">
                              <el-option label="高" value="high" />
                              <el-option label="中" value="medium" />
                              <el-option label="低" value="low" />
                            </el-select>
                            <span v-else>{{ item.priority }}</span>
                          </td>
                          <td>
                            <el-select v-if="selected.can_edit" v-model="item.archive_target" size="small" style="width: 100%" @change="actionsDirty = true">
                              <el-option label="任务模块" value="tasks" />
                              <el-option label="项目模块" value="project" />
                              <el-option label="知识库" value="kb" />
                              <el-option label="运营模块" value="operations" />
                            </el-select>
                            <span v-else>{{ targetLabel(item.archive_target) }}</span>
                          </td>
                          <td>
                            <div class="act-cell-ops">
                              <span v-if="item.archived_task_id" class="jc-pill up">已建任务</span>
                              <span v-else-if="item.archived_milestone_id" class="jc-pill up">已建节点</span>
                              <el-button v-else-if="selected.can_edit" size="small" link type="danger" @click="removeActionInline(idx)">删</el-button>
                            </div>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>

                <!-- D. 已归档溯源快捷区 -->
                <div v-if="selected.archive_records?.length" class="section-block archived-strip">
                  <div class="sec-hd">
                    <div>
                      <div class="jc-eyebrow">ARCHIVED · 业务落库直达</div>
                      <h3>已归档至 {{ selected.archive_records.length }} 项业务记录</h3>
                    </div>
                    <el-button size="small" link type="primary" @click="tab = 'review'">补充归档其他模块 →</el-button>
                  </div>
                  <div class="arch-chips">
                    <button
                      v-for="(rec, idx) in selected.archive_records"
                      :key="idx"
                      type="button"
                      class="arch-link-chip"
                      @click="openRoute(rec.route)"
                    >
                      <span class="jc-pill brand">{{ rec.module_label || rec.module }}</span>
                      <span>{{ rec.title }}</span>
                      <span class="jc-muted">↗</span>
                    </button>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <!-- TAB 2: 可交互方案白板 -->
            <el-tab-pane name="whiteboard">
              <template #label>
                方案白板
                <span v-if="selected.whiteboard?.nodes?.length" class="tab-badge jc-num">{{ selected.whiteboard.nodes.length }}</span>
              </template>
              <MeetingWhiteboard
                ref="whiteboardRef"
                :meeting="selected"
                :users="users"
                :can-edit="!!selected.can_edit"
                @updated="onMeetingUpdated"
                @jump-segment="jumpToSegment"
                @open-route="openRoute"
              />
            </el-tab-pane>

            <!-- TAB 3: 输入 · 录音与时间轴转写 -->
            <el-tab-pane name="transcript">
              <template #label>
                录音与转写
                <span v-if="selected.transcript_segments?.length" class="tab-badge jc-num">{{ selected.transcript_segments.length }}</span>
              </template>
              <div class="tr-workspace">
                <MeetingAudioPlayer
                  v-if="selected.audio"
                  ref="transcriptPlayer"
                  :meeting-id="selected.id"
                  :audio="selected.audio"
                  :duration-hint="selected.duration_seconds"
                />

                <div class="tr-toolbar">
                  <el-input v-model="transcriptQuery" size="small" clearable placeholder="在会议转写中检索关键词…" style="max-width: 320px" />
                  <div class="tr-right-btns">
                    <el-button v-if="selected.can_edit" size="small" @click="openStudio('record', selected)">补录 / 替换录音</el-button>
                    <el-button v-if="selected.can_edit && selected.audio" size="small" :loading="retranscribing" @click="triggerRetranscribe">重新转写</el-button>
                    <el-button v-if="selected.can_edit" size="small" :type="editingTranscript ? 'primary' : 'default'" @click="toggleTranscriptEdit">
                      {{ editingTranscript ? '保存转写修订' : '人工纠错全文' }}
                    </el-button>
                  </div>
                </div>

                <div v-if="editingTranscript" class="tr-edit-box">
                  <el-input v-model="transcriptDraft" type="textarea" :rows="16" maxlength="500000" />
                  <div class="tr-edit-foot">
                    <el-button @click="editingTranscript = false">取消</el-button>
                    <el-button type="primary" :loading="savingInline" @click="saveTranscriptEdit">保存转写正文</el-button>
                  </div>
                </div>

                <div v-else-if="filteredSegments.length" class="seg-list">
                  <div
                    v-for="seg in filteredSegments"
                    :key="seg.id"
                    :id="`meeting-seg-${seg.id}`"
                    class="seg-row"
                    :class="{ highlighted: highlightedSegId === seg.id }"
                  >
                    <button type="button" class="seg-time jc-num" @click="seekAudioSeconds(seg.start)" title="点击跳转录音该时刻播放">
                      {{ fmtDuration(seg.start) }}
                    </button>
                    <div class="seg-body">
                      <span v-if="seg.speaker" class="seg-speaker">{{ seg.speaker }}</span>
                      <span class="seg-text">{{ seg.text }}</span>
                    </div>
                    <el-button v-if="selected.can_edit" size="small" text type="primary" @click="pinSegmentToWhiteboard(seg)">
                      + 摘录到白板
                    </el-button>
                  </div>
                </div>

                <pre v-else class="raw-transcript">{{ selected.transcript || selected.transcription?.message || '暂无转写内容，请录制或上传音频，或点击「人工纠错全文」直接录入。' }}</pre>
              </div>
            </el-tab-pane>

            <!-- TAB 4: 人工审核与四模块一键归档 -->
            <el-tab-pane name="review">
              <template #label>
                审核与一键归档
                <span v-if="selected.review_status === 'pending_review'" class="tab-dot warn"></span>
                <span v-else-if="selected.review_status === 'approved'" class="tab-dot up"></span>
              </template>
              <MeetingArchivePanel
                :meeting="selected"
                @updated="onMeetingUpdated"
                @open-route="openRoute"
              />
            </el-tab-pane>
          </el-tabs>
        </div>
      </section>

      <section v-else class="jc-card empty-stage">
        <div class="empty-inner">
          <div class="jc-eyebrow">MEETING INTELLIGENCE WORKBENCH</div>
          <h2>选择左侧会议，或立即开启一场云端会议录音</h2>
          <p class="jc-muted">支持实时分片云存防丢、流式自动转写、AI 方案分析、可交互白板联动、人工审核驳回，以及一键归档到任务、项目、知识库和运营模块。</p>
          <div class="empty-ctas">
            <el-button type="primary" size="large" @click="openStudio('record')">● 开始现场录音</el-button>
            <el-button size="large" @click="anarlogOpen = true">同步 Anarlog 本地会议</el-button>
          </div>
        </div>
      </section>
    </div>

    <!-- 弹窗 1: 工作台录音舱 / 上传录音新建 -->
    <MeetingRecorder
      v-model="studioOpen"
      :departments="departments"
      :users="users"
      :target-meeting="studioTarget"
      :initial-mode="studioMode"
      @saved="onStudioSaved"
    />

    <!-- 弹窗 2: Anarlog 同步中心 -->
    <AnarlogSyncDialog
      v-model="anarlogOpen"
      :departments="departments"
      :users="users"
      @synced="onAnarlogSynced"
    />

    <!-- 弹窗 3: 会议内容人工修订抽屉 -->
    <el-drawer v-model="editOpen" title="人工修订会议结论与权限" size="min(680px, 95vw)" destroy-on-close>
      <div class="edit-form">
        <label class="e-lbl">会议标题</label>
        <el-input v-model="editForm.title" maxlength="200" />

        <div class="e-two">
          <div>
            <label class="e-lbl">共享范围</label>
            <el-select v-model="editForm.visibility" style="width: 100%">
              <el-option label="全公司" value="company" />
              <el-option label="指定部门" value="department" />
              <el-option label="指定成员" value="selected" />
            </el-select>
          </div>
          <div>
            <label class="e-lbl">关键词（逗号分隔）</label>
            <el-input v-model="editForm.keywordsText" placeholder="智慧校园, 二期方案" />
          </div>
        </div>

        <div v-if="editForm.visibility === 'department'">
          <label class="e-lbl">共享部门</label>
          <el-select v-model="editForm.department_ids" multiple filterable style="width: 100%">
            <el-option v-for="d in departments" :key="d.id" :value="d.id" :label="d.name" />
          </el-select>
        </div>
        <div v-if="editForm.visibility === 'selected'">
          <label class="e-lbl">共享成员</label>
          <el-select v-model="editForm.member_ids" multiple filterable style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :value="u.id" :label="u.name" />
          </el-select>
        </div>

        <label class="e-lbl">一句话核心结论（Executive Conclusion）</label>
        <el-input v-model="editForm.executive_conclusion" type="textarea" :rows="2" maxlength="1000" />

        <label class="e-lbl">结构化会议摘要</label>
        <el-input v-model="editForm.summary" type="textarea" :rows="6" maxlength="100000" />

        <div class="e-sec-hd">
          <label class="e-lbl">核心决策列表</label>
          <el-button size="small" link type="primary" @click="editForm.decisions.push({ id: `dec-${Date.now().toString(36)}`, title: '', detail: '', owner: '', status: 'proposed' })">+ 添加决策</el-button>
        </div>
        <div v-for="(d, idx) in editForm.decisions" :key="d.id || idx" class="e-item-box">
          <div class="e-item-row">
            <el-input v-model="d.title" size="small" placeholder="决策标题" />
            <el-button size="small" link type="danger" @click="editForm.decisions.splice(idx, 1)">删除</el-button>
          </div>
          <el-input v-model="d.detail" size="small" placeholder="补充说明 / 依据（选填）" />
        </div>

        <div class="e-sec-hd">
          <label class="e-lbl">风险与阻塞列表</label>
          <el-button size="small" link type="primary" @click="editForm.risks.push({ id: `risk-${Date.now().toString(36)}`, title: '', severity: 'medium', mitigation: '' })">+ 添加风险</el-button>
        </div>
        <div v-for="(r, idx) in editForm.risks" :key="r.id || idx" class="e-item-box">
          <div class="e-item-row">
            <el-input v-model="r.title" size="small" placeholder="风险描述" />
            <el-select v-model="r.severity" size="small" style="width: 96px">
              <el-option label="高" value="high" />
              <el-option label="中" value="medium" />
              <el-option label="低" value="low" />
            </el-select>
            <el-button size="small" link type="danger" @click="editForm.risks.splice(idx, 1)">删除</el-button>
          </div>
          <el-input v-model="r.mitigation" size="small" placeholder="应对建议（选填）" />
        </div>
      </div>

      <template #footer>
        <el-button @click="editOpen = false">取消</el-button>
        <el-button type="primary" :loading="savingEdit" @click="submitEdit">保存修订并联动白板</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import api from '@/api/client'
import AnarlogSyncDialog from '@/components/meetings/AnarlogSyncDialog.vue'
import MeetingArchivePanel from '@/components/meetings/MeetingArchivePanel.vue'
import MeetingAudioPlayer from '@/components/meetings/MeetingAudioPlayer.vue'
import MeetingRecorder from '@/components/meetings/MeetingRecorder.vue'
import MeetingWhiteboard from '@/components/meetings/MeetingWhiteboard.vue'
import { deleteMenu, recordRemoval } from '@/composables/useRecordDeletion'

const router = useRouter()

const rows = ref([])
const stats = ref({ total: 0, draft: 0, processing: 0, pending_review: 0, approved: 0, rejected: 0, archived: 0, anarlog: 0 })
const selected = ref(null)
const loading = ref(false)
const query = ref('')
const activeFilter = ref('all')
const sourceFilter = ref('')
const tab = ref('overview')

const departments = ref([])
const users = ref([])

const studioOpen = ref(false)
const studioMode = ref('record')
const studioTarget = ref(null)
const anarlogOpen = ref(false)

const analyzing = ref(false)
const retranscribing = ref(false)
const recovering = ref(false)
const savingInline = ref(false)

const editableActions = ref([])
const actionsDirty = ref(false)

const transcriptQuery = ref('')
const editingTranscript = ref(false)
const transcriptDraft = ref('')
const highlightedSegId = ref('')

const overviewPlayer = ref(null)
const transcriptPlayer = ref(null)
const whiteboardRef = ref(null)

const editOpen = ref(false)
const savingEdit = ref(false)
const editForm = reactive({
  title: '',
  visibility: 'company',
  department_ids: [],
  member_ids: [],
  executive_conclusion: '',
  summary: '',
  keywordsText: '',
  decisions: [],
  risks: [],
})

let pollTimer = null

const kpiPills = computed(() => [
  { key: 'all', label: '全部会议', count: stats.value.total || 0 },
  { key: 'processing', label: '转写 / 处理中', count: stats.value.processing || 0 },
  { key: 'pending_review', label: '待人工审核', count: stats.value.pending_review || 0 },
  { key: 'approved', label: '审核通过', count: stats.value.approved || 0 },
  { key: 'rejected', label: '已驳回待改', count: stats.value.rejected || 0 },
  { key: 'archived', label: '已归档落地', count: stats.value.archived || 0 },
])

const isTranscribing = computed(() => ['queued', 'transcribing'].includes(selected.value?.transcription?.status))

const workflowSteps = computed(() => {
  const m = selected.value
  if (!m) return []
  const hasAudioOrText = !!(m.audio || m.transcript)
  const trReady = m.transcription?.status === 'ready' || !!(m.transcript && !isTranscribing.value)
  const aiReady = !!(m.summary || m.decisions?.length || m.action_items?.length)
  const wbReady = !!(m.whiteboard?.nodes?.length)
  const approved = ['approved', 'archived'].includes(m.review_status)
  const archived = m.review_status === 'archived' || !!(m.archive_records?.length)
  return [
    { key: 'record', title: '1. 录音输入', sub: m.audio ? '已存云端' : (m.transcript ? '文字录入' : '待录制'), done: hasAudioOrText, current: !hasAudioOrText },
    { key: 'transcribe', title: '2. 自动转写', sub: isTranscribing.value ? `${m.transcription?.progress || 10}%` : (trReady ? '已就绪' : '待转写'), done: trReady, current: hasAudioOrText && !trReady },
    { key: 'analyze', title: '3. AI 整理', sub: aiReady ? `${m.decisions?.length || 0}决策/${m.action_items?.length || 0}待办` : '待分析', done: aiReady, current: trReady && !aiReady },
    { key: 'whiteboard', title: '4. 方案白板', sub: wbReady ? `${m.whiteboard.nodes.length} 节点` : '待构建', done: wbReady, current: aiReady && !wbReady },
    { key: 'review', title: '5. 人工审核', sub: statusLabel(m.review_status), done: approved, current: aiReady && !approved },
    { key: 'archive', title: '6. 一键归档', sub: archived ? `已落地 ${m.archive_records?.length || 0} 项` : '四模块分发', done: archived, current: approved && !archived },
  ]
})

const filteredSegments = computed(() => {
  const list = selected.value?.transcript_segments || []
  const q = transcriptQuery.value.trim().toLowerCase()
  if (!q) return list
  return list.filter(s => (s.text || '').toLowerCase().includes(q) || (s.speaker || '').toLowerCase().includes(q))
})

const visibilityLabel = v => ({ company: '全公司', department: '指定部门', selected: '指定成员' }[v] || v)
const sourceLabel = v => ({ workbench: '工作台', anarlog_local: 'Anarlog 本机', anarlog_sync: 'Anarlog 同步', wecom: '企业微信' }[v] || v)
const targetLabel = v => ({ tasks: '任务模块', project: '项目模块', kb: '知识库', operations: '运营模块' }[v] || '任务模块')
const statusLabel = s => ({
  draft: '草稿',
  processing: '处理中',
  pending_review: '待审核',
  approved: '已通过',
  rejected: '已驳回',
  archived: '已归档',
}[s] || '草稿')
const statusPillClass = s => ({
  draft: '',
  processing: 'info',
  pending_review: 'warn',
  approved: 'up',
  rejected: 'down',
  archived: 'brand',
}[s] || '')

function fmtDateTime(val) {
  if (!val) return '时间待补充'
  const d = new Date(val)
  return Number.isNaN(d.getTime()) ? String(val) : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function fmtDuration(sec) {
  const s = Math.max(0, Math.floor(sec || 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  const pad = n => String(n).padStart(2, '0')
  return h ? `${pad(h)}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`
}

function syncInlineState(row) {
  editableActions.value = JSON.parse(JSON.stringify(row?.action_items || []))
  actionsDirty.value = false
  editingTranscript.value = false
  transcriptDraft.value = row?.transcript || ''
}

watch(() => [selected.value?.id, selected.value?.revision], () => {
  syncInlineState(selected.value)
})

function selectFilter(key) {
  activeFilter.value = key
  load()
}

async function load(keepId = null) {
  loading.value = true
  try {
    const params = { q: query.value, source: sourceFilter.value }
    if (activeFilter.value !== 'all') params.review_status = activeFilter.value
    const r = await api.get('/meetings', params)
    rows.value = r.items || []
    if (r.stats) stats.value = r.stats
    const targetId = keepId || selected.value?.id
    if (targetId) {
      const found = rows.value.find(item => item.id === targetId)
      if (found) selected.value = found
      else if (rows.value[0]) selected.value = rows.value[0]
      else selected.value = null
    } else if (rows.value[0]) {
      selected.value = rows.value[0]
    }
  } finally {
    loading.value = false
  }
}

async function refreshSelectedSilent() {
  if (!selected.value?.id) return
  try {
    const fresh = await api.get(`/meetings/${selected.value.id}`, {}, { silent: true })
    const wasTrans = ['queued', 'transcribing'].includes(selected.value?.transcription?.status)
    selected.value = fresh
    const idx = rows.value.findIndex(r => r.id === fresh.id)
    if (idx !== -1) rows.value[idx] = fresh
    if (wasTrans && fresh.transcription?.status === 'ready') {
      ElMessage.success('云端音频转写已完成')
      load(fresh.id)
    }
  } catch {}
}

function ensurePolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
  if (isTranscribing.value) {
    pollTimer = window.setInterval(() => {
      if (isTranscribing.value) refreshSelectedSilent()
      else { clearInterval(pollTimer); pollTimer = null }
    }, 3000)
  }
}

watch(tab, (nextTab) => {
  if (nextTab === 'whiteboard') {
    nextTick(() => whiteboardRef.value?.fitView?.())
  }
})

watch(isTranscribing, ensurePolling, { immediate: true })

function selectMeeting(row) {
  selected.value = row
  highlightedSegId.value = ''
}

function openStudio(mode = 'record', target = null) {
  studioMode.value = mode
  studioTarget.value = target
  studioOpen.value = true
}

function onStudioSaved(row) {
  if (row?.id) {
    selected.value = row
    load(row.id)
  } else {
    load()
  }
}

function onAnarlogSynced(items) {
  const first = items?.[0]
  load(first?.id || selected.value?.id)
}

function onMeetingUpdated(row) {
  if (!row) return
  selected.value = row
  const idx = rows.value.findIndex(r => r.id === row.id)
  if (idx !== -1) rows.value[idx] = row
  else load(row.id)
}

async function runAnalyze() {
  if (!selected.value || analyzing.value) return
  analyzing.value = true
  try {
    const updated = await api.post(`/meetings/${selected.value.id}/analyze`, {}, { timeout: 130000 })
    onMeetingUpdated(updated)
    ElMessage.success('AI 深度整理完成，方案白板已自动生成')
    load(updated.id)
  } finally {
    analyzing.value = false
  }
}

async function triggerRetranscribe() {
  if (!selected.value || retranscribing.value) return
  retranscribing.value = true
  try {
    const updated = await api.post(`/meetings/${selected.value.id}/retranscribe`)
    onMeetingUpdated(updated)
    ElMessage.info('已重新提交后台转写任务')
  } finally {
    retranscribing.value = false
  }
}

async function recoverCloudChunks() {
  const sess = selected.value?.recording_session
  if (!selected.value || !sess?.session_id || recovering.value) return
  recovering.value = true
  try {
    const fd = new FormData()
    fd.append('session_id', sess.session_id)
    fd.append('filename', `recovered-${selected.value.id}.webm`)
    fd.append('duration_seconds', String(sess.duration_seconds || 0))
    fd.append('auto_analyze', 'true')
    const updated = await api.post(`/meetings/${selected.value.id}/audio/finalize`, fd, { timeout: 180000 })
    onMeetingUpdated(updated)
    ElMessage.success('云端录音已成功恢复并启动自动转写')
  } finally {
    recovering.value = false
  }
}

function addActionInline() {
  editableActions.value.push({
    id: `act-${Date.now().toString(36).slice(-5)}`,
    title: '',
    detail: '',
    owner: '',
    owner_id: null,
    due_date: '',
    priority: 'medium',
    status: 'pending',
    archive_target: 'tasks',
  })
  actionsDirty.value = true
}

function onActionOwnerChange(item) {
  const u = users.value.find(x => x.id === item.owner_id)
  item.owner = u ? u.name : ''
  actionsDirty.value = true
}

function removeActionInline(idx) {
  editableActions.value.splice(idx, 1)
  actionsDirty.value = true
}

async function saveActionsInline() {
  if (!selected.value || savingInline.value) return
  const cleaned = editableActions.value.filter(a => (a.title || '').trim())
  savingInline.value = true
  try {
    const updated = await api.patch(`/meetings/${selected.value.id}`, {
      action_items: cleaned,
      expected_revision: selected.value.revision,
    })
    onMeetingUpdated(updated)
    actionsDirty.value = false
    ElMessage.success('行动项已保存并同步至方案白板')
  } finally {
    savingInline.value = false
  }
}

function toggleTranscriptEdit() {
  if (editingTranscript.value) {
    saveTranscriptEdit()
  } else {
    transcriptDraft.value = selected.value?.transcript || ''
    editingTranscript.value = true
  }
}

async function saveTranscriptEdit() {
  if (!selected.value || savingInline.value) return
  savingInline.value = true
  try {
    const updated = await api.patch(`/meetings/${selected.value.id}`, {
      transcript: transcriptDraft.value,
      expected_revision: selected.value.revision,
    })
    onMeetingUpdated(updated)
    editingTranscript.value = false
    ElMessage.success('转写内容已保存')
  } finally {
    savingInline.value = false
  }
}

async function pinSegmentToWhiteboard(seg) {
  tab.value = 'whiteboard'
  await nextTick()
  whiteboardRef.value?.addNode('input', {
    title: `原话依据 [${fmtDuration(seg.start)}]`,
    content: seg.text,
    transcript_ref: seg.id,
  })
  ElMessage.success('已摘录到方案白板，记得点击「保存并联动同步」')
}

async function jumpToSegment(segId) {
  if (!segId || !selected.value) return
  const seg = (selected.value.transcript_segments || []).find(s => s.id === segId)
  tab.value = 'transcript'
  highlightedSegId.value = segId
  await nextTick()
  const el = document.getElementById(`meeting-seg-${segId}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  if (seg && typeof seg.start === 'number') {
    transcriptPlayer.value?.seekTo(seg.start)
  }
}

function seekAudioSeconds(sec) {
  const target = Number(sec || 0)
  if (tab.value === 'transcript') transcriptPlayer.value?.seekTo(target)
  else overviewPlayer.value?.seekTo(target)
}

function jumpToStep(key) {
  if (key === 'record' && selected.value?.can_edit && !selected.value?.audio) openStudio('record', selected.value)
  else if (key === 'record' || key === 'transcribe') tab.value = 'transcript'
  else if (key === 'analyze') tab.value = 'overview'
  else if (key === 'whiteboard') tab.value = 'whiteboard'
  else if (key === 'review' || key === 'archive') tab.value = 'review'
}

function openRoute(route) {
  if (!route) return
  router.push(route)
}

function openEditDialog() {
  const m = selected.value
  if (!m) return
  editForm.title = m.title || ''
  editForm.visibility = m.visibility || 'company'
  editForm.department_ids = [...(m.department_ids || [])]
  editForm.member_ids = [...(m.member_ids || [])]
  editForm.executive_conclusion = m.executive_conclusion || ''
  editForm.summary = m.summary || ''
  editForm.keywordsText = (m.keywords || []).join(', ')
  editForm.decisions = JSON.parse(JSON.stringify(m.decisions || []))
  editForm.risks = JSON.parse(JSON.stringify(m.risks || []))
  editOpen.value = true
}

async function submitEdit() {
  if (!selected.value || savingEdit.value) return
  savingEdit.value = true
  try {
    const keywords = editForm.keywordsText.split(/[,，、\s]+/).map(s => s.trim()).filter(Boolean)
    const updated = await api.patch(`/meetings/${selected.value.id}`, {
      title: editForm.title,
      visibility: editForm.visibility,
      department_ids: editForm.department_ids,
      member_ids: editForm.member_ids,
      executive_conclusion: editForm.executive_conclusion,
      summary: editForm.summary,
      keywords,
      decisions: editForm.decisions.filter(d => (d.title || '').trim()),
      risks: editForm.risks.filter(r => (r.title || '').trim()),
      expected_revision: selected.value.revision,
    })
    onMeetingUpdated(updated)
    editOpen.value = false
    ElMessage.success('会议内容已保存，方案白板已同步更新')
  } finally {
    savingEdit.value = false
  }
}

function meetingMenu(event, row) {
  deleteMenu(
    event,
    recordRemoval('meeting', row.id, row.title, () => {
      if (selected.value?.id === row.id) selected.value = null
      load()
    }, {
      title: '删除会议',
      menuLabel: '删除会议',
      description: `确认删除「${row.title}」？需要输入删除密码，删除后会议将从共享库移除。`,
    }),
  )
}

onMounted(async () => {
  await load()
  try {
    const r = await api.get('/meetings/options')
    departments.value = r.departments || []
    users.value = r.users || []
  } catch {}
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<style scoped>
.meetings-hub { display: grid; gap: 16px; }

/* 顶部 KPI 状态条 */
.kpi-strip { display: flex; gap: 10px; flex-wrap: wrap; }
.kpi-chip {
  display: inline-flex; align-items: center; gap: 10px;
  padding: 8px 14px; border-radius: 999px;
  border: 1px solid var(--jc-line); background: #fff;
  cursor: pointer; transition: all 0.15s ease;
}
.kpi-chip:hover { border-color: var(--jc-brand); }
.kpi-chip.active { background: var(--jc-brand); border-color: var(--jc-brand); color: #fff; }
.kpi-chip.active .kpi-label { color: rgba(255, 255, 255, 0.85); }
.kpi-label { font-size: 12.5px; color: var(--jc-ink-3); }
.kpi-val { font-size: 14px; }

/* 主双栏布局 */
.hub-grid {
  display: grid;
  grid-template-columns: minmax(300px, 360px) minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}

/* 左侧会议列表 */
.list-col { display: flex; flex-direction: column; max-height: calc(100vh - 200px); min-height: 600px; overflow: hidden; }
.list-head { display: grid; gap: 8px; padding: 12px; border-bottom: 1px solid var(--jc-line-2); background: var(--jc-surface-2); }
.list-head-row { display: flex; gap: 6px; align-items: center; }
.list-scroll { overflow-y: auto; flex: 1; padding: 8px; display: grid; gap: 8px; align-content: start; }

.m-card {
  width: 100%; text-align: left; font: inherit; cursor: pointer;
  border: 1px solid var(--jc-line-2); border-left: 3px solid var(--jc-line);
  border-radius: 10px; background: #fff; padding: 12px 13px;
  display: grid; gap: 7px; transition: all 0.15s ease;
}
.m-card:hover { border-color: var(--jc-line); background: var(--jc-surface-2); }
.m-card.active { border-color: var(--jc-brand); border-left-color: var(--jc-brand); background: var(--jc-brand-50); }
.m-card.st-pending_review { border-left-color: var(--jc-warn); }
.m-card.st-approved { border-left-color: var(--jc-up); }
.m-card.st-rejected { border-left-color: var(--jc-down); }
.m-card.st-archived { border-left-color: var(--jc-brand); }
.m-card-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.m-title { font-size: 14px; color: var(--jc-ink); line-height: 1.4; }
.m-meta { display: flex; gap: 5px; flex-wrap: wrap; }
.m-snippet {
  margin: 0; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.5;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.m-foot { display: flex; gap: 6px; flex-wrap: wrap; }
.foot-tag { font-size: 11px; padding: 1px 7px; border-radius: 4px; background: var(--jc-surface-2); color: var(--jc-ink-3); border: 1px solid var(--jc-line-2); }
.foot-tag.up { background: var(--jc-up-bg); color: var(--jc-up); border-color: transparent; }
.foot-tag.brand { background: var(--jc-brand-50); color: var(--jc-brand); border-color: transparent; }
.foot-tag.arch { background: #1d1f24; color: #f6f4ef; border-color: transparent; }

/* 右侧工作台 */
.detail-col { display: grid; gap: 14px; min-width: 0; }

/* 6步管线 */
.pipeline-bar {
  display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));
  padding: 10px 12px; gap: 8px; background: #fff;
}
.pipe-step {
  display: flex; align-items: center; gap: 8px;
  border: 1px solid var(--jc-line-2); border-radius: 8px; padding: 8px 10px;
  background: var(--jc-surface-2); text-align: left; cursor: pointer; font: inherit;
  transition: all 0.14s ease;
}
.pipe-step:hover { border-color: var(--jc-brand); }
.pipe-step.done { background: #f4faf6; border-color: rgba(47, 107, 79, 0.28); }
.pipe-step.current { background: var(--jc-brand-50); border-color: var(--jc-brand); }
.pipe-num {
  width: 22px; height: 22px; border-radius: 50%; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 11.5px; font-weight: 700; background: var(--jc-line-2); color: var(--jc-ink-2);
}
.pipe-step.done .pipe-num { background: var(--jc-up); color: #fff; }
.pipe-step.current .pipe-num { background: var(--jc-brand); color: #fff; }
.pipe-text { display: grid; min-width: 0; }
.pipe-text b { font-size: 12px; color: var(--jc-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pipe-text small { font-size: 11px; color: var(--jc-ink-3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* 实时转写横幅 */
.transcribing-banner { padding: 14px 18px; display: grid; gap: 8px; background: #f8faff; border-color: var(--jc-brand-100); }
.tr-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; }

/* 管理层结论英雄卡 */
.hero-card { padding: 20px 22px; display: grid; gap: 14px; }
.hero-top { display: grid; gap: 12px; }
.hero-title-wrap { min-width: 0; }
.hero-badges { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
.hero-title { margin: 0; font-size: 22px; color: var(--jc-ink); line-height: 1.35; }
.hero-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; padding-top: 2px; }

.conclusion-box {
  background: linear-gradient(90deg, #f4f6fb 0%, #faf9f6 100%);
  border: 1px solid var(--jc-brand-100);
  border-left: 4px solid var(--jc-brand);
  border-radius: 10px;
  padding: 13px 16px;
}
.conclusion-label { font-size: 11px; letter-spacing: 0.08em; font-weight: 700; color: var(--jc-brand); margin-bottom: 5px; }
.conclusion-text { font-size: 15px; font-weight: 500; color: var(--jc-ink); line-height: 1.65; }

.kw-row { display: flex; gap: 8px; flex-wrap: wrap; }
.kw-tag { font-size: 12px; color: var(--jc-ink-2); background: var(--jc-surface-2); border: 1px solid var(--jc-line); padding: 2px 10px; border-radius: 999px; }

/* Tabs 主区 */
.tabs-card { padding: 10px 20px 20px; }
.tab-badge {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 18px; height: 18px; padding: 0 5px; margin-left: 5px;
  border-radius: 999px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 11px; font-weight: 600;
}
.tab-dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-left: 6px; vertical-align: middle; }
.tab-dot.warn { background: var(--jc-warn); }
.tab-dot.up { background: var(--jc-up); }

.overview-stack { display: grid; gap: 20px; padding-top: 8px; }
.section-block { display: grid; gap: 12px; }
.sec-hd { display: flex; align-items: flex-end; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.sec-hd h3 { margin: 3px 0 0; font-size: 16px; color: var(--jc-ink); }
.sec-tools { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }

.empty-inline {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 14px; border-radius: 10px; background: var(--jc-surface-2); border: 1px dashed var(--jc-line);
  font-size: 13px; color: var(--jc-ink-3);
}

.evidence-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 10px; }
.evidence-card {
  background: var(--jc-surface-2); border: 1px solid var(--jc-line-2); border-left: 3px solid var(--jc-c2);
  border-radius: 8px; padding: 10px 12px; display: grid; gap: 6px;
}
.evidence-card.bookmark { border-left-color: var(--jc-brand); }
.ev-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12.5px; }
.ev-jump { border: 0; background: none; color: var(--jc-brand); font-size: 12px; cursor: pointer; padding: 0; font-weight: 500; }
.ev-jump:hover { text-decoration: underline; }
.ev-quote { margin: 0; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.55; }

.summary-grid { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(280px, 1fr); gap: 16px; align-items: start; }
.summary-paper {
  background: var(--jc-surface-2); border: 1px solid var(--jc-line); border-radius: 10px; padding: 16px 18px;
  display: grid; gap: 14px;
}
.sub-cap { font-size: 12px; font-weight: 700; color: var(--jc-ink-3); letter-spacing: 0.04em; text-transform: uppercase; }
.summary-body { white-space: pre-wrap; line-height: 1.85; color: var(--jc-ink); font-size: 14px; }
.insights-wrap { border-top: 1px solid var(--jc-line-2); padding-top: 12px; display: grid; gap: 8px; }
.insight-list { display: grid; gap: 8px; }
.insight-item { background: #fff; border: 1px solid var(--jc-line-2); border-radius: 8px; padding: 10px 12px; }
.insight-item strong { font-size: 13px; color: var(--jc-brand); }
.insight-item p { margin: 4px 0 0; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.55; }

.dr-col { display: grid; gap: 12px; }
.dr-box {
  background: #fff; border: 1px solid var(--jc-line); border-radius: 10px; padding: 14px; display: grid; gap: 10px;
}
.dr-box.risk { background: #fffcfb; border-color: rgba(166, 61, 50, 0.22); }
.dr-hd { display: flex; align-items: center; justify-content: space-between; font-size: 13px; font-weight: 700; color: var(--jc-ink); }
.dr-list { display: grid; gap: 8px; }
.dec-card, .risk-card {
  padding: 10px 12px; border-radius: 8px; background: var(--jc-surface-2); border: 1px solid var(--jc-line-2);
  display: grid; gap: 5px;
}
.dec-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; font-size: 13px; }
.dec-detail { margin: 0; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.5; }
.dec-meta { display: flex; align-items: center; justify-content: space-between; gap: 8px; }

/* 行动项表格 */
.action-table-wrap { overflow-x: auto; border: 1px solid var(--jc-line); border-radius: 10px; }
.action-table { width: 100%; border-collapse: collapse; background: #fff; font-size: 13px; }
.action-table th {
  text-align: left; padding: 10px 12px; font-size: 12px; color: var(--jc-ink-3); font-weight: 600;
  background: var(--jc-surface-2); border-bottom: 1px solid var(--jc-line);
}
.action-table td { padding: 8px 10px; border-bottom: 1px solid var(--jc-line-2); vertical-align: middle; }
.action-table tr:last-child td { border-bottom: 0; }
.act-cell-ops { display: flex; align-items: center; gap: 6px; }

.archived-strip { padding-top: 12px; border-top: 1px solid var(--jc-line-2); }
.arch-chips { display: flex; gap: 10px; flex-wrap: wrap; }
.arch-link-chip {
  display: inline-flex; align-items: center; gap: 8px; padding: 7px 12px;
  border: 1px solid var(--jc-line); border-radius: 8px; background: var(--jc-surface-2);
  font: inherit; font-size: 13px; color: var(--jc-ink); cursor: pointer;
}
.arch-link-chip:hover { border-color: var(--jc-brand); background: var(--jc-brand-50); }

/* 转写工作区 */
.tr-workspace { display: grid; gap: 14px; padding-top: 8px; }
.tr-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.tr-right-btns { display: flex; gap: 8px; flex-wrap: wrap; }
.tr-edit-box { display: grid; gap: 10px; }
.tr-edit-foot { display: flex; justify-content: flex-end; gap: 8px; }
.seg-list { display: grid; gap: 8px; max-height: 560px; overflow-y: auto; padding-right: 4px; }
.seg-row {
  display: grid; grid-template-columns: 68px 1fr auto; gap: 12px; align-items: start;
  padding: 10px 12px; border-radius: 8px; border: 1px solid var(--jc-line-2); background: var(--jc-surface-2);
  transition: background 0.25s ease, border-color 0.25s ease;
}
.seg-row.highlighted { background: #fff4d8; border-color: var(--jc-warn); }
.seg-time {
  border: 1px solid var(--jc-brand-100); background: var(--jc-brand-50); color: var(--jc-brand);
  border-radius: 6px; padding: 3px 6px; font-size: 12px; font-weight: 600; cursor: pointer;
}
.seg-time:hover { background: var(--jc-brand); color: #fff; }
.seg-body { font-size: 13.5px; line-height: 1.7; color: var(--jc-ink); }
.seg-speaker { font-weight: 700; color: var(--jc-brand); margin-right: 6px; }
.raw-transcript {
  white-space: pre-wrap; line-height: 1.85; padding: 16px; border-radius: 10px;
  background: var(--jc-surface-2); border: 1px solid var(--jc-line-2); min-height: 220px; margin: 0;
}

/* 空状态 */
.empty-stage { min-height: 560px; display: flex; align-items: center; justify-content: center; padding: 32px; }
.empty-inner { max-width: 520px; text-align: center; display: grid; gap: 12px; }
.empty-inner h2 { margin: 0; font-size: 20px; }
.empty-ctas { display: flex; justify-content: center; gap: 10px; flex-wrap: wrap; margin-top: 6px; }

/* 编辑抽屉 */
.edit-form { display: grid; gap: 10px; }
.e-lbl { display: block; font-size: 12.5px; color: var(--jc-ink-3); font-weight: 600; margin-top: 4px; }
.e-two { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.e-sec-hd { display: flex; align-items: center; justify-content: space-between; margin-top: 6px; }
.e-item-box { display: grid; gap: 6px; padding: 10px; border: 1px solid var(--jc-line-2); border-radius: 8px; background: var(--jc-surface-2); }
.e-item-row { display: flex; gap: 8px; align-items: center; }

@media (max-width: 1180px) {
  .pipeline-bar { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .summary-grid { grid-template-columns: 1fr; }
}
@media (max-width: 920px) {
  .hub-grid { grid-template-columns: 1fr; }
  .list-col { max-height: 360px; min-height: 0; }
  .pipeline-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
