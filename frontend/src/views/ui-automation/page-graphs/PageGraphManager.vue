<template>
  <div class="page-graph-manager">
    <div class="toolbar">
      <div class="toolbar-left">
        <el-select
          v-model="selectedProjectId"
          placeholder="选择UI项目"
          filterable
          class="project-select"
          @change="handleProjectChange"
        >
          <el-option
            v-for="project in projects"
            :key="project.id"
            :label="project.name"
            :value="project.id"
          />
        </el-select>
        <el-input
          v-model="searchText"
          placeholder="输入功能描述检索图谱路径和元素"
          clearable
          class="search-input"
          @keyup.enter="handleSearch"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <el-button :disabled="!selectedProjectId" @click="handleSearch">
          <el-icon><Search /></el-icon>
          检索
        </el-button>
      </div>
      <div class="toolbar-right">
        <el-button :disabled="!selectedProjectId" @click="openCrawlDialog()">
          <el-icon><Refresh /></el-icon>
          爬取页面结构
        </el-button>
        <el-button type="primary" :disabled="!currentGraph" @click="openCrawlDialog(currentGraph)">
          <el-icon><RefreshRight /></el-icon>
          重新爬取
        </el-button>
      </div>
    </div>

    <el-row :gutter="16" class="summary-row">
      <el-col :span="6">
        <div class="metric">
          <div class="metric-value">{{ currentGraph?.summary?.pages || currentGraph?.node_count || 0 }}</div>
          <div class="metric-label">页面节点</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="metric">
          <div class="metric-value">{{ currentGraph?.summary?.elements || currentGraph?.element_count || 0 }}</div>
          <div class="metric-label">页面元素</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="metric">
          <div class="metric-value">{{ currentGraph?.summary?.edges || currentGraph?.edge_count || 0 }}</div>
          <div class="metric-label">操作路径</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="metric">
          <div class="metric-value metric-status">
            <el-tag v-if="currentGraph" :type="coverageType(currentGraph)" effect="plain">{{ coverageText(currentGraph) }}</el-tag>
            <span v-else>-</span>
          </div>
          <div class="metric-label">覆盖状态</div>
        </div>
      </el-col>
    </el-row>

    <el-table
      :data="graphs"
      v-loading="graphLoading"
      class="graph-table"
      height="260"
      highlight-current-row
      @current-change="selectGraph"
    >
      <el-table-column prop="name" label="图谱名称" min-width="220" show-overflow-tooltip />
      <el-table-column prop="status" label="状态" width="110">
        <template #default="{ row }">
          <el-tooltip
            v-if="row.error_message || row.progress?.error_message || row.progress?.last_error"
            :content="row.error_message || row.progress?.error_message || row.progress?.last_error"
            placement="top"
          >
            <el-tag :type="statusType(row.status)">{{ statusText(row.status) }}</el-tag>
          </el-tooltip>
          <el-tag v-else :type="statusType(row.status)">{{ statusText(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="start_url" label="起始地址" min-width="260" show-overflow-tooltip />
      <el-table-column label="规模" width="180">
        <template #default="{ row }">
          {{ row.node_count || row.summary?.pages || 0 }} 页 /
          {{ row.element_count || row.summary?.elements || 0 }} 元素 /
          {{ row.edge_count || row.summary?.edges || 0 }} 路径
        </template>
      </el-table-column>
      <el-table-column label="覆盖" width="170">
        <template #default="{ row }">
          <el-tooltip :content="coverageMessage(row)" placement="top">
            <el-tag :type="coverageType(row)" effect="plain">{{ coverageText(row) }}</el-tag>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="进度" min-width="280" show-overflow-tooltip>
        <template #default="{ row }">
          <div class="progress-cell">
            <span>
              {{ progressVisited(row) }}/{{ progressDiscovered(row) }} 状态
              <span v-if="progressPending(row) > 0">· 待展开 {{ progressPending(row) }}</span>
              <span v-else>· 队列已清空</span>
              · {{ row.progress?.clicked_count || 0 }}/{{ row.progress?.max_actions || row.crawl_config?.max_actions || '-' }} 操作
            </span>
            <span class="progress-url">{{ coverageMessage(row) || row.error_message || row.progress?.error_message || row.progress?.last_error || row.progress?.current_url || '' }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="completed_at" label="完成时间" width="180">
        <template #default="{ row }">{{ formatTime(row.completed_at || row.updated_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="410" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click.stop="openCrawlDialog(row)">更新</el-button>
          <el-button
            v-if="canResumeGraph(row)"
            size="small"
            type="primary"
            @click.stop="openCrawlDialog(row, 'resume')"
          >
            继续
          </el-button>
          <el-button
            v-if="['pending', 'running'].includes(row.status)"
            size="small"
            type="warning"
            @click.stop="handlePauseGraph(row)"
          >
            暂停
          </el-button>
          <el-button
            v-if="['pending', 'running'].includes(row.status)"
            size="small"
            type="info"
            @click.stop="handleCancelGraph(row)"
          >
            取消
          </el-button>
          <el-button
            size="small"
            :disabled="['pending', 'running'].includes(row.status)"
            @click.stop="handleCleanupDuplicateNodes(row)"
          >
            清理重复
          </el-button>
          <el-button size="small" type="danger" @click.stop="handleDeleteGraph(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-tabs v-model="activeTab" class="detail-tabs" @tab-change="loadGraphDetails">
      <el-tab-pane label="Graph" name="graph">
        <div class="topology-shell" v-loading="detailLoading">
          <div class="topology-main">
            <div class="topology-toolbar">
              <div class="topology-summary">
                <span>{{ nodes.length }} 个页面节点</span>
                <span>{{ edges.length }} 条操作边</span>
                <span>{{ elements.length }} 个元素样本</span>
              </div>
              <div class="topology-actions">
                <el-select v-model="topologyLayout" size="small" class="layout-select" @change="renderAllTopologyGraphs">
                  <el-option label="力导向" value="force" />
                  <el-option label="环形" value="circular" />
                </el-select>
                <el-button size="small" @click="zoomTopologyGraph(0.8)">缩小</el-button>
                <el-button size="small" @click="zoomTopologyGraph(1.25)">放大</el-button>
                <el-button size="small" @click="fitTopologyGraph">适配</el-button>
                <el-button size="small" type="primary" @click="openTopologyFullscreen">大屏查看</el-button>
              </div>
            </div>
            <div ref="graphChartRef" class="topology-chart" />
            <el-empty v-if="!nodes.length && !detailLoading" class="topology-empty" description="暂无图谱节点" />
          </div>
          <aside class="topology-inspector">
            <template v-if="selectedTopologyItem">
              <div class="inspector-header">
                <div>
                  <el-tag size="small" :type="selectedTopologyItem.type === 'edge' ? 'warning' : 'primary'">
                    {{ selectedTopologyItem.type === 'edge' ? '操作边' : '页面节点' }}
                  </el-tag>
                  <div class="inspector-title">{{ selectedTopologyItem.label }}</div>
                </div>
                <el-button
                  size="small"
                  type="primary"
                  text
                  @click="openEditDrawer(selectedTopologyItem.type, selectedTopologyItem.raw)"
                >
                  编辑
                </el-button>
              </div>
              <template v-if="selectedTopologyItem.type === 'node'">
                <div class="inspector-field">
                  <span>路径</span>
                  <strong>{{ selectedTopologyItem.raw.path || '-' }}</strong>
                </div>
                <div class="inspector-field">
                  <span>URL</span>
                  <strong>{{ selectedTopologyItem.raw.url || '-' }}</strong>
                </div>
                <div v-if="nodeDocumentTitle(selectedTopologyItem.raw)" class="inspector-field">
                  <span>浏览器标题</span>
                  <strong>{{ nodeDocumentTitle(selectedTopologyItem.raw) }}</strong>
                </div>
                <div class="inspector-field">
                  <span>元素/出口</span>
                  <strong>{{ selectedTopologyItem.raw.element_count || 0 }} / {{ selectedTopologyItem.raw.outgoing_count || 0 }}</strong>
                </div>
                <div class="inspector-section">
                  <div class="inspector-section-title">页面元素</div>
                  <button
                    v-for="element in selectedNodeElements.slice(0, 20)"
                    :key="element.id"
                    class="inspector-list-item"
                    type="button"
                    @click="openEditDrawer('element', element)"
                  >
                    <span>{{ element.name }}</span>
                    <small>{{ element.locator_strategy }}={{ element.locator_value }}</small>
                  </button>
                  <span v-if="!selectedNodeElements.length" class="graph-empty">无元素样本</span>
                </div>
                <div class="inspector-section">
                  <div class="inspector-section-title">出口路径</div>
                  <button
                    v-for="edge in selectedNodeEdges.slice(0, 20)"
                    :key="edge.id"
                    class="inspector-list-item"
                    type="button"
                    @click="selectTopologyEdge(edge)"
                  >
                    <span>{{ edge.trigger_text || edge.locator_value || 'click' }}</span>
                    <small>-> {{ edge.target_title || edge.target_path || edge.target }}</small>
                  </button>
                  <span v-if="!selectedNodeEdges.length" class="graph-empty">无出口</span>
                </div>
              </template>
              <template v-else>
                <div class="inspector-field">
                  <span>来源</span>
                  <strong>{{ selectedTopologyItem.raw.source_title || selectedTopologyItem.raw.source_path || selectedTopologyItem.raw.source }}</strong>
                </div>
                <div class="inspector-field">
                  <span>目标</span>
                  <strong>{{ selectedTopologyItem.raw.target_title || selectedTopologyItem.raw.target_path || selectedTopologyItem.raw.target }}</strong>
                </div>
                <div class="inspector-field">
                  <span>动作</span>
                  <strong>{{ selectedTopologyItem.raw.action_type || 'click' }}</strong>
                </div>
                <div class="inspector-field">
                  <span>触发文本</span>
                  <strong>{{ selectedTopologyItem.raw.trigger_text || '-' }}</strong>
                </div>
                <div class="inspector-field">
                  <span>定位器</span>
                  <strong>{{ selectedTopologyItem.raw.locator_strategy }}={{ selectedTopologyItem.raw.locator_value }}</strong>
                </div>
                <div class="inspector-section">
                  <div class="inspector-section-title">AI参考关键词</div>
                  <div class="graph-chip-list">
                    <span v-for="keyword in selectedTopologyItem.raw.keywords || []" :key="keyword" class="graph-chip">{{ keyword }}</span>
                    <span v-if="!(selectedTopologyItem.raw.keywords || []).length" class="graph-empty">无关键词</span>
                  </div>
                </div>
              </template>
            </template>
            <el-empty v-else description="点击拓扑节点或边查看详情" />
          </aside>
        </div>
      </el-tab-pane>
      <el-tab-pane label="检索结果" name="search">
        <el-table :data="searchResults" v-loading="searchLoading" height="360">
          <el-table-column prop="kind" label="类型" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="resultType(row.kind)">{{ resultKindText(row.kind) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="命中内容" min-width="260" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.kind === 'edge'">{{ row.source }} -> {{ row.target }}</span>
              <span v-else-if="row.kind === 'element'">{{ row.page }} / {{ row.name }}</span>
              <span v-else>{{ row.title || row.path }}</span>
            </template>
          </el-table-column>
          <el-table-column label="定位/触发" min-width="320" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.kind === 'page'">{{ row.url }}</span>
              <span v-else>{{ row.trigger_text || row.name }} {{ row.locator_strategy }}={{ row.locator_value }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="score" label="分数" width="80" />
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="页面节点" name="nodes">
        <el-table :data="nodes" v-loading="detailLoading" height="360">
          <el-table-column prop="title" label="页面标题" min-width="220" show-overflow-tooltip />
          <el-table-column prop="path" label="路径" min-width="220" show-overflow-tooltip />
          <el-table-column prop="url" label="URL" min-width="300" show-overflow-tooltip />
          <el-table-column prop="element_count" label="元素" width="90" />
          <el-table-column prop="outgoing_count" label="出口" width="90" />
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="页面元素" name="elements">
        <el-table :data="elements" v-loading="detailLoading" height="360">
          <el-table-column prop="page_title" label="页面" min-width="180" show-overflow-tooltip />
          <el-table-column prop="name" label="元素" min-width="180" show-overflow-tooltip />
          <el-table-column prop="element_type" label="类型" width="100" />
          <el-table-column label="唯一/稳定" width="110">
            <template #default="{ row }">
              <el-tag v-if="row.is_unique" size="small" type="success">唯一</el-tag>
              <el-tag v-if="row.is_stable" size="small" type="primary">稳定</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="定位器" min-width="360" show-overflow-tooltip>
            <template #default="{ row }">{{ row.locator_strategy }}={{ row.locator_value }}</template>
          </el-table-column>
          <el-table-column prop="platform_element_id" label="元素库ID" width="100" />
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="操作路径" name="edges">
        <el-table :data="edges" v-loading="detailLoading" height="360">
          <el-table-column label="来源" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.source_title || row.source_path }}</template>
          </el-table-column>
          <el-table-column prop="trigger_text" label="操作" min-width="160" show-overflow-tooltip />
          <el-table-column label="目标" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ row.target_title || row.target_path }}</template>
          </el-table-column>
          <el-table-column label="定位器" min-width="320" show-overflow-tooltip>
            <template #default="{ row }">{{ row.locator_strategy }}={{ row.locator_value }}</template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <el-dialog
      v-model="topologyFullscreenVisible"
      title="图谱拓扑图"
      fullscreen
      class="topology-fullscreen-dialog"
      @opened="renderFullscreenTopologyGraph"
      @closed="disposeFullscreenTopologyGraph"
    >
      <div class="topology-fullscreen">
        <div class="topology-toolbar">
          <div class="topology-summary">
            <span>{{ nodes.length }} 个页面节点</span>
            <span>{{ edges.length }} 条操作边</span>
            <span>缩放 {{ Math.round(topologyZoom * 100) }}%</span>
          </div>
          <div class="topology-actions">
            <el-select v-model="topologyLayout" size="small" class="layout-select" @change="renderAllTopologyGraphs">
              <el-option label="力导向" value="force" />
              <el-option label="环形" value="circular" />
            </el-select>
            <el-button size="small" @click="zoomTopologyGraph(0.8)">缩小</el-button>
            <el-button size="small" @click="zoomTopologyGraph(1.25)">放大</el-button>
            <el-button size="small" @click="fitTopologyGraph">适配</el-button>
          </div>
        </div>
        <div ref="fullscreenGraphChartRef" class="topology-fullscreen-chart" />
      </div>
    </el-dialog>

    <el-dialog
      v-model="crawlDialogVisible"
      :title="crawlDialogTitle"
      width="720px"
      :close-on-click-modal="false"
    >
      <el-form :model="crawlForm" label-width="120px">
        <el-form-item label="图谱名称">
          <el-input v-model="crawlForm.name" placeholder="例如：生产环境页面图谱" />
        </el-form-item>
        <el-form-item label="起始地址">
          <el-input v-model="crawlForm.start_url" placeholder="默认使用项目基础URL" />
        </el-form-item>
        <el-form-item label="登录地址">
          <el-input v-model="crawlForm.login_url" placeholder="默认使用起始地址" />
        </el-form-item>
        <el-form-item label="爬取模式">
          <el-segmented
            v-model="crawlForm.crawl_mode"
            :options="crawlModeOptions"
          />
        </el-form-item>
        <el-form-item label="附加入口">
          <div class="extra-entry-list">
            <div v-for="(_, index) in crawlForm.extra_start_urls" :key="index" class="extra-entry-row">
              <el-input
                v-model="crawlForm.extra_start_urls[index]"
                placeholder="可填写管理模式、工作台等补充入口地址"
              />
              <el-button
                circle
                :icon="Plus"
                title="新增附加入口"
                @click="addExtraEntry(index)"
              />
              <el-button
                circle
                :icon="Delete"
                title="删除附加入口"
                :disabled="crawlForm.extra_start_urls.length <= 1"
                @click="removeExtraEntry(index)"
              />
            </div>
          </div>
        </el-form-item>
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="账号">
              <el-input v-model="crawlForm.username" autocomplete="off" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="密码">
              <el-input v-model="crawlForm.password" type="password" show-password autocomplete="off" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="最大页面数">
              <el-input-number v-model="crawlForm.max_pages" :min="1" :max="1000" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="最大深度">
              <el-input-number v-model="crawlForm.max_depth" :min="1" :max="10" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="最大操作数">
              <el-input-number v-model="crawlForm.max_actions" :min="1" :max="10000" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="单页操作数">
              <el-input-number v-model="crawlForm.max_actions_per_page" :min="1" :max="300" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="运行时长">
              <el-input-number v-model="crawlForm.timeout_minutes" :min="1" :max="1440" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="失败重试">
              <el-input-number v-model="crawlForm.retry_count" :min="0" :max="5" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="高级定位">
          <el-input v-model="crawlForm.username_selector" placeholder="账号输入框CSS，可选" class="selector-input" />
          <el-input v-model="crawlForm.password_selector" placeholder="密码输入框CSS，可选" class="selector-input" />
          <el-input v-model="crawlForm.submit_selector" placeholder="登录按钮CSS，可选" />
        </el-form-item>
        <el-row v-if="crawlForm.crawl_mode === 'menu_driven'" :gutter="16">
          <el-col :span="16">
            <el-form-item label="菜单容器">
              <el-input v-model="crawlForm.menu_container_selector" placeholder="左侧菜单CSS，可选，如 .el-menu" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="菜单上限">
              <el-input-number v-model="crawlForm.menu_max_items" :min="10" :max="1000" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="动作黑名单">
          <el-select
            v-model="crawlForm.action_blacklist_keywords"
            multiple
            filterable
            allow-create
            default-first-option
            class="filter-rule-select"
            placeholder="输入后回车添加"
          >
            <el-option
              v-for="item in defaultActionBlacklistKeywords"
              :key="item"
              :label="item"
              :value="item"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="路由黑名单">
          <el-select
            v-model="crawlForm.blocked_route_patterns"
            multiple
            filterable
            allow-create
            default-first-option
            class="filter-rule-select"
            placeholder="输入后回车添加"
          >
            <el-option
              v-for="item in defaultBlockedRoutePatterns"
              :key="item"
              :label="item"
              :value="item"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="路由白名单">
          <el-select
            v-model="crawlForm.allowed_route_patterns"
            multiple
            filterable
            allow-create
            default-first-option
            class="filter-rule-select"
            placeholder="输入后回车添加"
          >
            <el-option
              v-for="item in defaultAllowedRoutePatterns"
              :key="item"
              :label="item"
              :value="item"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="选项">
          <el-checkbox v-model="crawlForm.headless">无头浏览器</el-checkbox>
          <el-checkbox v-model="crawlForm.sync_elements">同步高置信元素到元素库</el-checkbox>
          <el-checkbox v-model="crawlForm.allow_destructive_actions">允许点击危险操作</el-checkbox>
          <el-checkbox v-if="crawlForm.mode === 'resume'" v-model="crawlForm.rediscover_clicked_actions_on_resume">
            重新探索已点击动作
          </el-checkbox>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="crawlDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="crawlLoading" @click="submitCrawl">开始</el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="editDrawerVisible" :title="editDrawerTitle" size="520px">
      <el-form :model="editForm" label-width="110px">
        <template v-if="editType === 'node'">
          <el-form-item label="页面标题">
            <el-input v-model="editForm.title" />
          </el-form-item>
          <el-form-item label="页面路径">
            <el-input v-model="editForm.path" />
          </el-form-item>
          <el-form-item label="关键词">
            <el-select v-model="editForm.keywords" multiple filterable allow-create default-first-option />
          </el-form-item>
          <el-form-item label="页面文本">
            <el-input v-model="editForm.page_text" type="textarea" :rows="6" />
          </el-form-item>
        </template>
        <template v-else-if="editType === 'element'">
          <el-form-item label="元素名称">
            <el-input v-model="editForm.name" />
          </el-form-item>
          <el-form-item label="元素类型">
            <el-input v-model="editForm.element_type" />
          </el-form-item>
          <el-form-item label="定位策略">
            <el-select v-model="editForm.locator_strategy" filterable allow-create>
              <el-option v-for="item in locatorStrategyOptions" :key="item" :label="item" :value="item" />
            </el-select>
          </el-form-item>
          <el-form-item label="定位表达式">
            <el-input v-model="editForm.locator_value" type="textarea" :rows="4" />
          </el-form-item>
          <el-form-item label="关键词">
            <el-select v-model="editForm.action_keywords" multiple filterable allow-create default-first-option />
          </el-form-item>
          <el-form-item label="状态">
            <el-checkbox v-model="editForm.is_unique">唯一</el-checkbox>
            <el-checkbox v-model="editForm.is_stable">稳定</el-checkbox>
          </el-form-item>
        </template>
        <template v-else-if="editType === 'edge'">
          <el-form-item label="操作文本">
            <el-input v-model="editForm.trigger_text" />
          </el-form-item>
          <el-form-item label="动作类型">
            <el-input v-model="editForm.action_type" />
          </el-form-item>
          <el-form-item label="定位策略">
            <el-select v-model="editForm.locator_strategy" filterable allow-create>
              <el-option v-for="item in locatorStrategyOptions" :key="item" :label="item" :value="item" />
            </el-select>
          </el-form-item>
          <el-form-item label="定位表达式">
            <el-input v-model="editForm.locator_value" type="textarea" :rows="4" />
          </el-form-item>
          <el-form-item label="关键词">
            <el-select v-model="editForm.keywords" multiple filterable allow-create default-first-option />
          </el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="editDrawerVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" @click="saveGraphItem">保存</el-button>
      </template>
    </el-drawer>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, Plus, Refresh, RefreshRight, Search } from '@element-plus/icons-vue'
import {
  cancelUIPageGraph,
  cleanupDuplicateUIPageGraphNodes,
  crawlUIPageGraph,
  deleteUIPageGraph,
  getUIPageGraphDetail,
  getUIPageGraphEdges,
  getUIPageGraphElements,
  getUIPageGraphNodes,
  getUIPageGraphs,
  getUiProjects,
  pauseUIPageGraph,
  recrawlUIPageGraph,
  resumeUIPageGraph,
  searchUIPageGraph,
  updateUIPageGraphEdge,
  updateUIPageGraphElement,
  updateUIPageGraphNode
} from '@/api/ui_automation'
import { useUiAutomationStore } from '@/stores/uiAutomation'

const uiStore = useUiAutomationStore()
const projects = ref([])
const selectedProjectId = ref(uiStore.selectedProjectId ? Number(uiStore.selectedProjectId) : null)
const graphs = ref([])
const currentGraph = ref(null)
const graphLoading = ref(false)
const detailLoading = ref(false)
const crawlLoading = ref(false)
const editSaving = ref(false)
const searchLoading = ref(false)
const crawlDialogVisible = ref(false)
const editDrawerVisible = ref(false)
const activeTab = ref('graph')
const searchText = ref('')
const searchResults = ref([])
const nodes = ref([])
const elements = ref([])
const edges = ref([])
const editType = ref('')
const editId = ref(null)
const graphChartRef = ref(null)
const fullscreenGraphChartRef = ref(null)
const selectedTopologyItem = ref(null)
const topologyLayout = ref('force')
const topologyZoom = ref(1)
const topologyFullscreenVisible = ref(false)
let graphChart = null
let fullscreenGraphChart = null
let graphPollTimer = null
let detailRequestSeq = 0
const loadedDetailKey = ref('')
const locatorStrategyOptions = ['test-id', 'ID', 'name', 'CSS', 'XPath', 'text', 'placeholder', 'title', 'role', 'label']
const defaultActionBlacklistKeywords = [
  '帮助',
  '百度',
  '百度首页',
  '关于百度',
  'About Baidu',
  'hao123',
  '地图',
  '资讯',
  '新闻',
  '视频',
  '百科',
  '文库',
  '贴吧',
  '翻译'
]
const defaultBlockedRoutePatterns = ['help', 'baidu', 'hao123']
const defaultAllowedRoutePatterns = [
  '/#/homepage-personal',
  '/#/business-process',
  '/#/shell-design',
  '/#/dynamic-data-set',
  '/#/head-task'
]
const crawlModeOptions = [
  { label: '菜单驱动', value: 'menu_driven' },
  { label: '智能探索', value: 'smart' }
]

const selectedProject = computed(() => projects.value.find((item) => String(item.id) === String(selectedProjectId.value)))
const editDrawerTitle = computed(() => {
  return {
    node: '编辑页面节点',
    element: '编辑页面元素',
    edge: '编辑操作路径'
  }[editType.value] || '编辑图谱'
})
const crawlDialogTitle = computed(() => {
  if (crawlForm.mode === 'resume') return '继续爬取页面图谱'
  return crawlForm.graph_id ? '重新爬取页面图谱' : '爬取页面图谱'
})
const graphNodes = computed(() => {
  const elementMap = new Map()
  const edgeMap = new Map()
  elements.value.forEach((item) => {
    const list = elementMap.get(item.page_node) || []
    list.push(item)
    elementMap.set(item.page_node, list)
  })
  edges.value.forEach((item) => {
    const list = edgeMap.get(item.source) || []
    list.push(item)
    edgeMap.set(item.source, list)
  })
  return nodes.value.map((node) => ({
    ...node,
    elements: elementMap.get(node.id) || [],
    edges: edgeMap.get(node.id) || []
}))
})
const selectedNodeElements = computed(() => {
  if (selectedTopologyItem.value?.type !== 'node') return []
  const nodeId = selectedTopologyItem.value.raw.id
  return elements.value.filter((item) => item.page_node === nodeId)
})
const selectedNodeEdges = computed(() => {
  if (selectedTopologyItem.value?.type !== 'node') return []
  const nodeId = selectedTopologyItem.value.raw.id
  return edges.value.filter((item) => item.source === nodeId)
})

const editForm = reactive({
  title: '',
  path: '',
  page_text: '',
  keywords: [],
  name: '',
  element_type: '',
  locator_strategy: '',
  locator_value: '',
  action_keywords: [],
  is_unique: false,
  is_stable: false,
  trigger_text: '',
  action_type: ''
})

const crawlForm = reactive({
  mode: 'crawl',
  graph_id: null,
  project: null,
  name: '',
  start_url: '',
  login_url: '',
  extra_start_urls: [''],
  username: '',
  password: '',
  username_selector: '',
  password_selector: '',
  submit_selector: '',
  max_pages: 30,
  max_depth: 3,
  max_actions: 1000,
  max_actions_per_page: 80,
  timeout_minutes: 180,
  retry_count: 1,
  allow_destructive_actions: false,
  headless: true,
  sync_elements: false,
  rediscover_clicked_actions_on_resume: false,
  crawl_mode: 'menu_driven',
  menu_container_selector: '',
  menu_max_items: 300,
  action_blacklist_keywords: [...defaultActionBlacklistKeywords],
  blocked_route_patterns: [...defaultBlockedRoutePatterns],
  allowed_route_patterns: [...defaultAllowedRoutePatterns]
})

onMounted(async () => {
  window.addEventListener('resize', resizeTopologyGraph)
  await loadProjects()
  if (selectedProjectId.value) {
    await loadGraphs()
  }
})

onBeforeUnmount(() => {
  stopGraphPolling()
  window.removeEventListener('resize', resizeTopologyGraph)
  disposeTopologyGraph()
  disposeFullscreenTopologyGraph()
})

watch(activeTab, async (tab) => {
  if (tab === 'graph') {
    await nextTick()
    renderTopologyGraph()
  }
})

async function loadProjects() {
  const response = await getUiProjects({ page_size: 1000 })
  projects.value = response.data?.results || response.data || []
  if (!selectedProjectId.value && projects.value.length) {
    selectedProjectId.value = projects.value[0].id
    uiStore.setSelectedProject(selectedProjectId.value)
  }
}

async function handleProjectChange(projectId) {
  uiStore.setSelectedProject(projectId)
  currentGraph.value = null
  activeTab.value = 'graph'
  clearGraphDetails()
  await loadGraphs()
}

async function loadGraphs() {
  if (!selectedProjectId.value) return
  graphLoading.value = true
  try {
    const response = await getUIPageGraphs({ project: selectedProjectId.value, page_size: 50 })
    graphs.value = response.data?.results || response.data || []
    const previousId = currentGraph.value?.id
    const nextGraph = graphs.value.find((item) => item.id === previousId)
      || graphs.value.find((item) => item.status === 'running')
      || graphs.value.find((item) => item.status === 'completed')
      || graphs.value[0]
      || null
    if (currentGraph.value?.id !== nextGraph?.id) {
      clearGraphDetails()
    }
    currentGraph.value = nextGraph
    if (currentGraph.value) {
      await loadGraphDetails({ force: true })
    }
    if (searchText.value) {
      await handleSearch()
    } else {
      activeTab.value = 'graph'
    }
    refreshGraphPolling()
  } finally {
    graphLoading.value = false
  }
}

async function refreshGraphsSilently() {
  if (!selectedProjectId.value) return
  const response = await getUIPageGraphs({ project: selectedProjectId.value, page_size: 50 })
  graphs.value = response.data?.results || response.data || []
  if (currentGraph.value?.id) {
    currentGraph.value = graphs.value.find((item) => item.id === currentGraph.value.id) || currentGraph.value
  }
  refreshGraphPolling()
}

function refreshGraphPolling() {
  const hasRunning = graphs.value.some((item) => ['pending', 'running'].includes(item.status))
  if (hasRunning) {
    startGraphPolling()
  } else {
    stopGraphPolling()
  }
}

function startGraphPolling() {
  if (graphPollTimer) return
  graphPollTimer = window.setInterval(() => {
    refreshGraphsSilently().catch(() => {})
  }, 5000)
}

function stopGraphPolling() {
  if (!graphPollTimer) return
  window.clearInterval(graphPollTimer)
  graphPollTimer = null
}

function selectGraph(row) {
  if (!row) return
  if (currentGraph.value?.id !== row.id) {
    clearGraphDetails()
  }
  currentGraph.value = row
  loadGraphDetails({ force: true })
}

function clearGraphDetails() {
  searchResults.value = []
  nodes.value = []
  elements.value = []
  edges.value = []
  selectedTopologyItem.value = null
  loadedDetailKey.value = ''
  disposeTopologyGraph()
  disposeFullscreenTopologyGraph()
}

function responseRows(response) {
  return response.data?.results || response.data || []
}

async function loadGraphDetails(options = {}) {
  if (!currentGraph.value) return
  const graphId = currentGraph.value.id
  const mode = activeTab.value
  if (mode === 'search') {
    if (searchText.value) {
      await handleSearch()
    }
    return
  }
  const detailKey = `${graphId}:${mode}`
  if (!options.force && loadedDetailKey.value === detailKey) return
  const requestSeq = ++detailRequestSeq
  detailLoading.value = true
  try {
    if (mode === 'graph') {
      const detailRes = await getUIPageGraphDetail(graphId, {
        mode: 'overview',
        node_limit: 300,
        element_per_node: 12,
        edge_per_node: 30
      })
      if (requestSeq !== detailRequestSeq) return
      nodes.value = detailRes.data?.nodes || []
      elements.value = detailRes.data?.elements || []
      edges.value = detailRes.data?.edges || []
      loadedDetailKey.value = detailKey
      await nextTick()
      renderAllTopologyGraphs()
      return
    }
    const params = { graph: graphId, page_size: 1000 }
    if (mode === 'nodes') {
      const response = await getUIPageGraphNodes(params)
      if (requestSeq !== detailRequestSeq) return
      nodes.value = responseRows(response)
      loadedDetailKey.value = detailKey
      return
    }
    if (mode === 'elements') {
      const response = await getUIPageGraphElements(params)
      if (requestSeq !== detailRequestSeq) return
      elements.value = responseRows(response)
      loadedDetailKey.value = detailKey
      return
    }
    if (mode === 'edges') {
      const response = await getUIPageGraphEdges(params)
      if (requestSeq !== detailRequestSeq) return
      edges.value = responseRows(response)
      loadedDetailKey.value = detailKey
    }
  } finally {
    if (requestSeq === detailRequestSeq) {
      detailLoading.value = false
    }
  }
}

async function handleSearch() {
  if (!selectedProjectId.value) return
  searchLoading.value = true
  activeTab.value = 'search'
  try {
    const response = await searchUIPageGraph({
      project: selectedProjectId.value,
      graph_id: currentGraph.value?.id,
      query: searchText.value,
      limit: 120
    })
    searchResults.value = response.data?.results || []
  } finally {
    searchLoading.value = false
  }
}

function openCrawlDialog(graph = null, mode = 'recrawl') {
  const project = selectedProject.value
  const isResume = mode === 'resume'
  const savedConfig = graph?.crawl_config || {}
  const savedProgress = graph?.progress || {}
  crawlForm.mode = graph ? mode : 'crawl'
  crawlForm.graph_id = graph?.id || null
  crawlForm.project = selectedProjectId.value
  crawlForm.name = graph ? (isResume ? graph.name : `${graph.name}-更新`) : `${project?.name || 'UI项目'}页面图谱`
  crawlForm.start_url = graph?.start_url || project?.base_url || ''
  crawlForm.login_url = graph?.login_url || graph?.start_url || project?.base_url || ''
  crawlForm.extra_start_urls = normalizeExtraEntries(savedConfig.extra_start_urls)
  crawlForm.username = savedConfig.username || ''
  crawlForm.password = savedConfig.password || ''
  crawlForm.username_selector = savedConfig.username_selector || ''
  crawlForm.password_selector = savedConfig.password_selector || ''
  crawlForm.submit_selector = savedConfig.submit_selector || ''
  crawlForm.max_pages = savedConfig.max_pages || savedProgress.max_pages || 30
  crawlForm.max_depth = savedConfig.max_depth || savedProgress.max_depth || 3
  crawlForm.max_actions = savedConfig.max_actions || savedProgress.max_actions || 1000
  crawlForm.max_actions_per_page = savedConfig.max_actions_per_page || savedProgress.max_actions_per_page || 80
  crawlForm.timeout_minutes = savedConfig.timeout_minutes || savedProgress.timeout_minutes || 180
  crawlForm.retry_count = savedConfig.retry_count ?? 1
  crawlForm.allow_destructive_actions = savedConfig.allow_destructive_actions ?? false
  crawlForm.headless = savedConfig.headless ?? true
  crawlForm.sync_elements = savedConfig.sync_elements ?? false
  crawlForm.rediscover_clicked_actions_on_resume = isResume
    ? savedConfig.rediscover_clicked_actions_on_resume ?? ['explored', 'complete'].includes(savedProgress.coverage_status)
    : false
  crawlForm.crawl_mode = savedConfig.crawl_mode || 'menu_driven'
  crawlForm.menu_container_selector = savedConfig.menu_container_selector || ''
  crawlForm.menu_max_items = savedConfig.menu_max_items || 300
  crawlForm.action_blacklist_keywords = normalizeTextEntries(
    savedConfig.action_blacklist_keywords ?? savedConfig.blocked_action_keywords,
    defaultActionBlacklistKeywords
  )
  crawlForm.blocked_route_patterns = normalizeTextEntries(
    savedConfig.blocked_route_patterns ?? savedConfig.route_blacklist_patterns,
    defaultBlockedRoutePatterns
  )
  crawlForm.allowed_route_patterns = normalizeTextEntries(
    savedConfig.allowed_route_patterns ?? savedConfig.route_whitelist_patterns,
    defaultAllowedRoutePatterns
  )
  crawlDialogVisible.value = true
}

function normalizeExtraEntries(value) {
  let entries = []
  if (Array.isArray(value)) {
    entries = value
  } else if (typeof value === 'string') {
    entries = value.split(/[\r\n,]+/)
  } else if (value) {
    entries = [String(value)]
  }
  const normalized = entries.map((item) => String(item || '').trim()).filter(Boolean)
  return normalized.length ? normalized : ['']
}

function normalizedExtraEntryPayload() {
  const seen = new Set()
  return crawlForm.extra_start_urls
    .map((item) => String(item || '').trim())
    .filter((item) => {
      if (!item || seen.has(item)) return false
      seen.add(item)
      return true
    })
}

function normalizeTextEntries(value, fallback = []) {
  let entries = []
  if (Array.isArray(value)) {
    entries = value
  } else if (typeof value === 'string') {
    entries = value.split(/[\r\n,]+/)
  } else if (value) {
    entries = [String(value)]
  } else {
    entries = fallback
  }
  const seen = new Set()
  return entries
    .map((item) => String(item || '').trim())
    .filter((item) => {
      const key = item.toLowerCase()
      if (!item || seen.has(key)) return false
      seen.add(key)
      return true
    })
}

function addExtraEntry(index) {
  crawlForm.extra_start_urls.splice(index + 1, 0, '')
}

function removeExtraEntry(index) {
  if (crawlForm.extra_start_urls.length <= 1) return
  crawlForm.extra_start_urls.splice(index, 1)
}

async function submitCrawl() {
  if (!selectedProjectId.value) return
  crawlLoading.value = true
  try {
    const payload = {
      ...crawlForm,
      project: selectedProjectId.value,
      extra_start_urls: normalizedExtraEntryPayload(),
      rediscover_clicked_actions_on_resume: Boolean(crawlForm.rediscover_clicked_actions_on_resume),
      crawl_mode: crawlForm.crawl_mode || 'menu_driven',
      menu_container_selector: String(crawlForm.menu_container_selector || '').trim(),
      menu_max_items: Number(crawlForm.menu_max_items || 300),
      action_blacklist_keywords: normalizeTextEntries(crawlForm.action_blacklist_keywords),
      blocked_route_patterns: normalizeTextEntries(crawlForm.blocked_route_patterns),
      allowed_route_patterns: normalizeTextEntries(crawlForm.allowed_route_patterns)
    }
    let response
    if (crawlForm.mode === 'resume' && crawlForm.graph_id) {
      response = await resumeUIPageGraph(crawlForm.graph_id, payload)
    } else if (crawlForm.graph_id) {
      response = await recrawlUIPageGraph(crawlForm.graph_id, payload)
    } else {
      response = await crawlUIPageGraph(payload)
    }
    ElMessage.success(response.data?.message || '页面图谱爬取任务已提交')
    crawlDialogVisible.value = false
    await loadGraphs()
    startGraphPolling()
    activeTab.value = 'graph'
  } catch (error) {
    const message = error.response?.data?.error || error.response?.data?.detail || '页面图谱爬取失败'
    ElMessage.error(message)
  } finally {
    crawlLoading.value = false
  }
}

async function handleDeleteGraph(graph) {
  if (!graph?.id) return
  try {
    await ElMessageBox.confirm(
      `确认删除页面图谱“${graph.name}”？删除后会同时删除节点、元素和路径。`,
      '删除页面图谱',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
    const response = await deleteUIPageGraph(graph.id)
    ElMessage.success(response.data?.message || '页面图谱已删除')
    if (currentGraph.value?.id === graph.id) {
      currentGraph.value = null
      nodes.value = []
      elements.value = []
      edges.value = []
      searchResults.value = []
    }
    await loadGraphs()
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || error.response?.data?.error || '页面图谱删除失败')
  }
}

async function handleCancelGraph(graph) {
  if (!graph?.id) return
  try {
    await ElMessageBox.confirm(
      `确认取消页面图谱“${graph.name}”的爬取任务？已爬取的数据会保留。`,
      '取消爬取',
      { type: 'warning', confirmButtonText: '取消爬取', cancelButtonText: '关闭' }
    )
    const response = await cancelUIPageGraph(graph.id)
    ElMessage.success(response.data?.message || '页面图谱爬取已取消')
    await loadGraphs()
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || error.response?.data?.error || '取消页面图谱爬取失败')
  }
}

async function handlePauseGraph(graph) {
  if (!graph?.id) return
  try {
    await ElMessageBox.confirm(
      `确认暂停页面图谱“${graph.name}”的爬取任务？已爬取的数据和剩余队列会保留，后续可点击“继续”恢复。`,
      '暂停爬取',
      { type: 'warning', confirmButtonText: '暂停爬取', cancelButtonText: '关闭' }
    )
    const response = await pauseUIPageGraph(graph.id)
    ElMessage.success(response.data?.message || '页面图谱爬取已暂停')
    await loadGraphs()
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || error.response?.data?.error || '暂停页面图谱爬取失败')
  }
}

async function handleCleanupDuplicateNodes(graph) {
  if (!graph?.id) return
  if (['pending', 'running'].includes(graph.status)) {
    ElMessage.warning('图谱正在爬取中，请先暂停或取消后再清理重复节点')
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认清理页面图谱“${graph.name}”中的重复节点？系统会合并同一路由/同URL节点，并重连操作路径。`,
      '清理重复节点',
      { type: 'warning', confirmButtonText: '清理重复', cancelButtonText: '取消' }
    )
    const response = await cleanupDuplicateUIPageGraphNodes(graph.id)
    ElMessage.success(response.data?.message || '重复节点清理完成')
    clearGraphDetails()
    await loadGraphs()
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || error.response?.data?.error || '清理重复节点失败')
  }
}

function resetEditForm() {
  Object.assign(editForm, {
    title: '',
    path: '',
    page_text: '',
    keywords: [],
    name: '',
    element_type: '',
    locator_strategy: '',
    locator_value: '',
    action_keywords: [],
    is_unique: false,
    is_stable: false,
    trigger_text: '',
    action_type: ''
  })
}

function openEditDrawer(type, item) {
  resetEditForm()
  editType.value = type
  editId.value = item.id
  if (type === 'node') {
    Object.assign(editForm, {
      title: item.title || '',
      path: item.path || '',
      page_text: item.page_text || '',
      keywords: Array.isArray(item.keywords) ? [...item.keywords] : []
    })
  } else if (type === 'element') {
    Object.assign(editForm, {
      name: item.name || '',
      element_type: item.element_type || '',
      locator_strategy: item.locator_strategy || '',
      locator_value: item.locator_value || '',
      action_keywords: Array.isArray(item.action_keywords) ? [...item.action_keywords] : [],
      is_unique: Boolean(item.is_unique),
      is_stable: Boolean(item.is_stable)
    })
  } else if (type === 'edge') {
    Object.assign(editForm, {
      trigger_text: item.trigger_text || '',
      action_type: item.action_type || 'click',
      locator_strategy: item.locator_strategy || '',
      locator_value: item.locator_value || '',
      keywords: Array.isArray(item.keywords) ? [...item.keywords] : []
    })
  }
  editDrawerVisible.value = true
}

function buildEditPayload() {
  if (editType.value === 'node') {
    return {
      title: editForm.title,
      path: editForm.path,
      page_text: editForm.page_text,
      keywords: editForm.keywords || []
    }
  }
  if (editType.value === 'element') {
    return {
      name: editForm.name,
      element_type: editForm.element_type,
      locator_strategy: editForm.locator_strategy,
      locator_value: editForm.locator_value,
      action_keywords: editForm.action_keywords || [],
      is_unique: Boolean(editForm.is_unique),
      is_stable: Boolean(editForm.is_stable)
    }
  }
  return {
    trigger_text: editForm.trigger_text,
    action_type: editForm.action_type || 'click',
    locator_strategy: editForm.locator_strategy,
    locator_value: editForm.locator_value,
    keywords: editForm.keywords || []
  }
}

async function saveGraphItem() {
  if (!editId.value || !editType.value) return
  editSaving.value = true
  try {
    const payload = buildEditPayload()
    if (editType.value === 'node') {
      await updateUIPageGraphNode(editId.value, payload)
    } else if (editType.value === 'element') {
      await updateUIPageGraphElement(editId.value, payload)
    } else {
      await updateUIPageGraphEdge(editId.value, payload)
    }
    ElMessage.success('图谱已更新')
    editDrawerVisible.value = false
    loadedDetailKey.value = ''
    await loadGraphDetails({ force: true })
  } catch (error) {
    ElMessage.error(error.response?.data?.detail || '图谱更新失败')
  } finally {
    editSaving.value = false
  }
}

function nodeDisplayName(node) {
  return node.metadata?.semantic_title || node.title || node.path || node.url || `页面 ${node.id}`
}

function nodeDocumentTitle(node) {
  const documentTitle = node.metadata?.document_title || ''
  return documentTitle && documentTitle !== nodeDisplayName(node) ? documentTitle : ''
}

function edgeDisplayName(edge) {
  return edge.trigger_text || edge.locator_value || edge.action_type || 'click'
}

function buildTopologyOption() {
  const nodeIds = new Set(nodes.value.map((item) => item.id))
  const chartNodes = nodes.value.map((node) => {
    const elementCount = Number(node.element_count || 0)
    const outgoingCount = Number(node.outgoing_count || 0)
    return {
      id: `node-${node.id}`,
      name: `node-${node.id}`,
      labelText: nodeDisplayName(node),
      value: elementCount,
      symbolSize: Math.max(34, Math.min(82, 34 + outgoingCount * 3 + elementCount * 0.4)),
      category: outgoingCount > 0 ? 0 : 1,
      raw: node,
      label: {
        show: true,
        formatter: compactLabel(nodeDisplayName(node), 18)
      },
      tooltip: {
        formatter: [
          `<strong>${escapeHtml(nodeDisplayName(node))}</strong>`,
          `路径：${escapeHtml(node.path || '-')}`,
          `元素：${elementCount}`,
          `出口：${outgoingCount}`
        ].join('<br/>')
      }
    }
  })
  const chartEdges = edges.value
    .filter((edge) => nodeIds.has(edge.source) && nodeIds.has(edge.target))
    .map((edge) => ({
      id: `edge-${edge.id}`,
      source: `node-${edge.source}`,
      target: `node-${edge.target}`,
      labelText: edgeDisplayName(edge),
      raw: edge,
      lineStyle: {
        width: edge.locator_value ? 1.6 : 1,
        opacity: edge.locator_value ? 0.62 : 0.32
      },
      label: {
        show: Boolean(edge.trigger_text),
        formatter: compactLabel(edgeDisplayName(edge), 12)
      },
      tooltip: {
        formatter: [
          `<strong>${escapeHtml(edgeDisplayName(edge))}</strong>`,
          `来源：${escapeHtml(edge.source_title || edge.source_path || String(edge.source))}`,
          `目标：${escapeHtml(edge.target_title || edge.target_path || String(edge.target))}`,
          `定位：${escapeHtml(edge.locator_strategy || '')}=${escapeHtml(edge.locator_value || '')}`
        ].join('<br/>')
      }
    }))
  return {
    animationDurationUpdate: 450,
    tooltip: {
      confine: true
    },
    legend: {
      top: 8,
      left: 12,
      data: ['有出口页面', '末端页面']
    },
    series: [
      {
        type: 'graph',
        layout: topologyLayout.value,
        zoom: topologyZoom.value,
        top: 48,
        left: 12,
        right: 12,
        bottom: 12,
        roam: true,
        draggable: true,
        focusNodeAdjacency: true,
        scaleLimit: {
          min: 0.2,
          max: 5
        },
        edgeSymbol: ['none', 'arrow'],
        edgeSymbolSize: 8,
        categories: [
          { name: '有出口页面', itemStyle: { color: '#409eff' } },
          { name: '末端页面', itemStyle: { color: '#909399' } }
        ],
        force: {
          repulsion: 520,
          gravity: 0.08,
          edgeLength: [90, 220],
          layoutAnimation: true
        },
        circular: {
          rotateLabel: false
        },
        lineStyle: {
          color: '#8aa4c8',
          curveness: 0.08
        },
        label: {
          color: '#1f2937',
          fontSize: 11,
          width: 120,
          overflow: 'truncate'
        },
        edgeLabel: {
          show: true,
          color: '#6b7280',
          fontSize: 10,
          width: 90,
          overflow: 'truncate'
        },
        data: chartNodes,
        links: chartEdges
      }
    ]
  }
}

function renderTopologyGraph() {
  if (activeTab.value !== 'graph' || !graphChartRef.value || !nodes.value.length) return
  graphChart = renderTopologyChart(graphChartRef.value, graphChart)
  resizeTopologyGraph()
}

function renderFullscreenTopologyGraph() {
  if (!topologyFullscreenVisible.value || !fullscreenGraphChartRef.value || !nodes.value.length) return
  fullscreenGraphChart = renderTopologyChart(fullscreenGraphChartRef.value, fullscreenGraphChart)
  resizeTopologyGraph()
}

function renderAllTopologyGraphs() {
  renderTopologyGraph()
  renderFullscreenTopologyGraph()
}

function renderTopologyChart(container, chart) {
  if (!container) return chart
  const instance = chart || echarts.init(container)
  if (!chart) {
    instance.on('click', handleTopologyClick)
  }
  instance.setOption(buildTopologyOption(), true)
  instance.resize()
  return instance
}

function handleTopologyClick(params) {
  const type = params.dataType === 'edge' ? 'edge' : 'node'
  const raw = params.data?.raw
  if (!raw) return
  selectedTopologyItem.value = {
    type,
    raw,
    label: type === 'edge' ? edgeDisplayName(raw) : nodeDisplayName(raw)
  }
}

function selectTopologyEdge(edge) {
  selectedTopologyItem.value = {
    type: 'edge',
    raw: edge,
    label: edgeDisplayName(edge)
  }
}

function fitTopologyGraph() {
  selectedTopologyItem.value = null
  topologyZoom.value = 1
  renderAllTopologyGraphs()
}

function zoomTopologyGraph(factor) {
  const nextZoom = Number((topologyZoom.value * factor).toFixed(2))
  topologyZoom.value = Math.max(0.2, Math.min(5, nextZoom))
  renderAllTopologyGraphs()
}

async function openTopologyFullscreen() {
  topologyFullscreenVisible.value = true
  await nextTick()
  renderFullscreenTopologyGraph()
}

function resizeTopologyGraph() {
  if (graphChart) {
    graphChart.resize()
  }
  if (fullscreenGraphChart) {
    fullscreenGraphChart.resize()
  }
}

function disposeTopologyGraph() {
  if (!graphChart) return
  graphChart.off('click', handleTopologyClick)
  graphChart.dispose()
  graphChart = null
}

function disposeFullscreenTopologyGraph() {
  if (!fullscreenGraphChart) return
  fullscreenGraphChart.off('click', handleTopologyClick)
  fullscreenGraphChart.dispose()
  fullscreenGraphChart = null
}

function compactLabel(value, maxLength) {
  const text = String(value || '')
  return text.length > maxLength ? `${text.slice(0, maxLength)}...` : text
}

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}

function statusType(status) {
  return {
    completed: 'success',
    running: 'warning',
    failed: 'danger',
    pending: 'info',
    timeout: 'danger',
    paused: 'warning',
    cancelled: 'info'
  }[status] || 'info'
}

function statusText(status) {
  return {
    completed: '已完成',
    running: '运行中',
    failed: '失败',
    pending: '等待中',
    timeout: '已超时',
    paused: '已暂停',
    cancelled: '已取消'
  }[status] || status
}

function graphCoverage(row) {
  if (row?.progress?.coverage_status || row?.progress?.pending_state_count !== undefined) return row.progress
  return row?.summary?.coverage || row?.crawl_state?.coverage || row?.progress || {}
}

function graphMenuCoverage(row) {
  const coverage = graphCoverage(row)
  const summaryCoverage = row?.summary?.menu_coverage || row?.crawl_state?.menu_coverage || {}
  const total = Number(coverage.menu_total ?? summaryCoverage.total ?? 0)
  if (!total) return null
  return {
    total,
    visited: Number(coverage.menu_visited ?? summaryCoverage.visited ?? 0),
    failed: Number(coverage.menu_failed ?? summaryCoverage.failed ?? 0),
    blocked: Number(coverage.menu_blocked ?? summaryCoverage.blocked ?? 0),
    pending: Number(coverage.menu_pending ?? summaryCoverage.pending ?? 0)
  }
}

function menuCoverageMessage(row) {
  const menuCoverage = graphMenuCoverage(row)
  if (!menuCoverage) return ''
  return `菜单覆盖 ${menuCoverage.visited}/${menuCoverage.total}，失败 ${menuCoverage.failed}，待访问 ${menuCoverage.pending}`
}

function progressDiscovered(row) {
  const coverage = graphCoverage(row)
  return Number(coverage.discovered_state_count ?? row?.node_count ?? row?.summary?.pages ?? 0)
}

function progressVisited(row) {
  const coverage = graphCoverage(row)
  const visited = Number(coverage.visited_state_count ?? coverage.visited_count ?? 0)
  if (visited > 0) return visited
  if (row?.status === 'completed' && progressPending(row) === 0) {
    return progressDiscovered(row)
  }
  return visited
}

function progressPending(row) {
  const coverage = graphCoverage(row)
  const pending = coverage.pending_state_count ?? coverage.queued_count
  if (pending !== undefined && pending !== null) return Math.max(0, Number(pending) || 0)
  return Math.max(0, progressDiscovered(row) - Number(coverage.visited_state_count || 0))
}

function coverageStatus(row) {
  const coverage = graphCoverage(row)
  if (coverage.coverage_status) {
    if (coverage.coverage_status === 'complete' && coverage.termination_reason === 'queue_empty') {
      return 'explored'
    }
    return coverage.coverage_status
  }
  if (['failed'].includes(row?.status)) return 'failed'
  if (['timeout', 'paused', 'cancelled'].includes(row?.status)) return 'incomplete'
  if (row?.status === 'running') return 'running'
  if (row?.status === 'completed') return progressPending(row) > 0 ? 'incomplete' : 'unknown'
  return 'unknown'
}

function coverageType(row) {
  return {
    complete: 'success',
    explored: 'success',
    limited: 'warning',
    incomplete: 'warning',
    running: 'primary',
    failed: 'danger',
    unknown: 'info'
  }[coverageStatus(row)] || 'info'
}

function coverageText(row) {
  return {
    complete: '覆盖完成',
    explored: '本轮完成',
    limited: '达到上限',
    incomplete: row?.status === 'paused' ? '已暂停' : '可继续',
    running: '爬取中',
    failed: '覆盖失败',
    unknown: '待确认'
  }[coverageStatus(row)] || '待确认'
}

function coverageMessage(row) {
  const coverage = graphCoverage(row)
  const pending = progressPending(row)
  const status = coverageStatus(row)
  const menuMessage = menuCoverageMessage(row)
  if (status === 'running') {
    const currentUrl = row?.progress?.current_url || ''
    const runningMessage = pending > 0
      ? `正在爬取，待展开 ${pending} 个状态${currentUrl ? ` · ${currentUrl}` : ''}`
      : `正在爬取，待展开队列已清空${currentUrl ? ` · ${currentUrl}` : ''}`
    return menuMessage ? `${menuMessage}；${runningMessage}` : runningMessage
  }
  if (status === 'incomplete' && pending > 0) {
    const message = `仍有 ${pending} 个已发现状态未展开，建议继续爬取`
    return menuMessage ? `${menuMessage}；${message}` : message
  }
  if (row?.error_message || coverage.error_message || coverage.last_error) {
    return row?.error_message || coverage.error_message || coverage.last_error
  }
  if (status === 'limited') {
    const message = '已达到页面数或操作数上限，可能仍有页面未爬取'
    return menuMessage ? `${menuMessage}；${message}` : message
  }
  if (status === 'explored') {
    const message = coverage.coverage_message || '当前已发现的待展开队列已清空，不代表业务页面全量覆盖'
    return menuMessage && !message.includes('菜单覆盖') ? `${menuMessage}；${message}` : message
  }
  if (status === 'complete') {
    const message = '待展开队列已清空，未触达上限'
    return menuMessage ? `${menuMessage}；${message}` : message
  }
  if (coverage.coverage_message) return coverage.coverage_message
  return menuMessage || row?.progress?.current_url || ''
}

function canResumeGraph(row) {
  return ['failed', 'timeout', 'paused', 'cancelled'].includes(row?.status)
    || row?.status === 'completed'
    || progressPending(row) > 0
}

function resultType(kind) {
  return {
    page: 'info',
    edge: 'warning',
    element: 'success'
  }[kind] || 'info'
}

function resultKindText(kind) {
  return {
    page: '页面',
    edge: '路径',
    element: '元素'
  }[kind] || kind
}

function formatTime(value) {
  if (!value) return '-'
  return new Date(value).toLocaleString()
}
</script>

<style scoped>
.page-graph-manager {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.project-select {
  width: 240px;
}

.search-input {
  width: 360px;
}

.summary-row {
  margin: 0;
}

.metric {
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  padding: 14px 16px;
  background: #fff;
}

.metric-value {
  font-size: 24px;
  font-weight: 700;
  line-height: 1.2;
  color: #1f2937;
}

.metric-label {
  margin-top: 4px;
  font-size: 13px;
  color: #6b7280;
}

.metric-status {
  display: flex;
  align-items: center;
  min-height: 29px;
}

.graph-table,
.detail-tabs {
  background: #fff;
}

.progress-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  font-size: 12px;
  line-height: 1.35;
}

.progress-url {
  overflow: hidden;
  color: #6b7280;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topology-shell {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 360px;
  gap: 12px;
  min-height: 560px;
  padding: 12px;
  border: 1px solid #e5e7eb;
  background: #fff;
}

.topology-main,
.topology-inspector {
  min-width: 0;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
}

.topology-main {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 536px;
}

.topology-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 46px;
  padding: 8px 10px;
  border-bottom: 1px solid #e5e7eb;
}

.topology-summary,
.topology-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.topology-summary {
  font-size: 12px;
  color: #6b7280;
}

.layout-select {
  width: 110px;
}

.topology-chart {
  flex: 1;
  min-height: 488px;
}

.topology-empty {
  position: absolute;
  inset: 48px 0 0;
  pointer-events: none;
}

.topology-fullscreen {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 88px);
  min-height: 0;
  border: 1px solid #e5e7eb;
  background: #fff;
}

.topology-fullscreen-chart {
  flex: 1;
  min-height: 0;
}

:deep(.topology-fullscreen-dialog .el-dialog__body) {
  padding: 0 16px 16px;
}

.topology-inspector {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 536px;
  overflow: auto;
  padding: 14px;
}

.inspector-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px solid #e5e7eb;
}

.inspector-title {
  margin-top: 8px;
  color: #1f2937;
  font-size: 15px;
  font-weight: 700;
  line-height: 1.35;
  word-break: break-word;
}

.inspector-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0;
  border-bottom: 1px solid #f1f5f9;
}

.inspector-field span,
.inspector-list-item small {
  color: #6b7280;
  font-size: 12px;
}

.inspector-field strong {
  color: #1f2937;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.45;
  word-break: break-word;
}

.inspector-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.inspector-section-title {
  color: #374151;
  font-size: 13px;
  font-weight: 700;
}

.inspector-list-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  min-height: 42px;
  padding: 8px;
  border: 1px solid #d1d5db;
  border-radius: 4px;
  background: #f9fafb;
  color: #374151;
  cursor: pointer;
  text-align: left;
}

.inspector-list-item span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.inspector-list-item:hover {
  border-color: #409eff;
  color: #1d4ed8;
}

.graph-chip-list,
.graph-edge-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.graph-chip,
.graph-edge {
  max-width: 100%;
  border: 1px solid #d1d5db;
  border-radius: 4px;
  background: #f9fafb;
  color: #374151;
  cursor: pointer;
  font-size: 12px;
}

.graph-chip {
  height: 26px;
  padding: 0 8px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.graph-edge {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 28px;
  padding: 5px 8px;
  text-align: left;
}

.graph-chip:hover,
.graph-edge:hover {
  border-color: #409eff;
  color: #1d4ed8;
}

.graph-more,
.graph-empty {
  font-size: 12px;
  color: #6b7280;
}

.selector-input {
  margin-bottom: 8px;
}

.filter-rule-select {
  width: 100%;
}

.extra-entry-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.extra-entry-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 32px 32px;
  align-items: center;
  gap: 8px;
  width: 100%;
}

@media (max-width: 1200px) {
  .topology-shell {
    grid-template-columns: 1fr;
  }

  .topology-inspector {
    max-height: none;
  }
}
</style>

