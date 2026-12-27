import { defineComponent, reactive, ref, onMounted, onUnmounted } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { api } from '../api.js';
import { formatBytes, formatSpeed, formatGiB, truncate } from '../utils.js';

const TIME_OPTIONS = [
    { value: 10, label: '10分钟' },
    { value: 30, label: '30分钟' },
    { value: 60, label: '1小时' },
    { value: 360, label: '6小时' },
    { value: 1440, label: '24小时' },
];

export default defineComponent({
    name: 'Dashboard',
    setup() {
        const stats = reactive({
            upspeed: 0,
            dlspeed: 0,
            up_total: 0,
            dl_total: 0,
            free_space: 0,
            timestamp: '',
        });
        const torrents = ref([]);
        const totalActive = ref(0);
        const torrentLimits = reactive({ max_downloading: 0, max_total: 0 });
        const torrentsError = ref('');
        const busyHash = ref('');
        const checkDialog = ref(false);
        const checking = ref(false);
        const adding = ref(false);
        const checkResult = ref(null);
        const checkError = ref('');
        const selectedKey = ref('');
        const selectedRange = ref(10);
        const health = ref({ ok: true, missing: [] });

        async function loadStats() {
            try {
                const data = await api.get('/api/stats');
                Object.assign(stats, data.status);
            } catch (e) {
                console.error('加载统计数据出错:', e);
            }
        }

        async function loadTorrents() {
            try {
                const data = await api.get('/api/torrents');
                torrents.value = data.torrents;
                totalActive.value = data.torrents.length;
                torrentLimits.max_downloading = data.max_downloading;
                torrentLimits.max_total = data.max_total;
                torrentsError.value = '';
            } catch (e) {
                torrentsError.value = e.message || '读取种子列表失败';
            }
        }

        async function runAction(row, action) {
            busyHash.value = row.hash;
            try {
                await api.post(`/api/torrents/${row.hash}/${action}`);
                ElMessage.success('已执行');
                await loadTorrents();
            } catch (e) {
                ElMessage.error(e.message || '操作失败');
            } finally {
                busyHash.value = '';
            }
        }

        async function removeTorrent(row, deleteFiles) {
            const text = deleteFiles
                ? `将删除种子「${row.name}」以及已下载的文件，释放 ${formatBytes(row.size * row.progress)} 空间。确定继续？`
                : `将从下载器移除种子「${row.name}」，但保留已下载的文件（不会释放空间）。确定继续？`;
            try {
                await ElMessageBox.confirm(text, deleteFiles ? '删除种子和文件' : '仅移除种子', { type: 'warning' });
            } catch (e) {
                return;
            }
            busyHash.value = row.hash;
            try {
                await api.delete(`/api/torrents/${row.hash}?delete_files=${deleteFiles ? 1 : 0}`);
                ElMessage.success('已删除');
                await loadTorrents();
            } catch (e) {
                ElMessage.error(e.message || '删除失败');
            } finally {
                busyHash.value = '';
            }
        }

        let checkTimer = null;

        function stopCheckPolling() {
            if (checkTimer) clearTimeout(checkTimer);
            checkTimer = null;
        }

        async function loadCheck() {
            try {
                const data = await api.get('/api/seedbox/check');
                checkResult.value = data;
                checkError.value = '';
                const keep = data.candidates.find(c => c.key === selectedKey.value && c.addable);
                if (!keep) selectedKey.value = data.recommended || '';
                stopCheckPolling();
                if (data.refresh?.running && checkDialog.value) {
                    checkTimer = setTimeout(loadCheck, 3000);
                }
            } catch (e) {
                checkError.value = e.message || '检查失败';
            }
        }

        async function runCheck() {
            checkDialog.value = true;
            checking.value = true;
            try {
                await api.post('/api/seedbox/refresh');
            } catch (e) {
                ElMessage.warning('启动站点刷新失败，先展示上次抓取的数据');
            }
            await loadCheck();
            checking.value = false;
        }

        function selectedCandidate() {
            return checkResult.value?.candidates?.find(c => c.key === selectedKey.value);
        }

        function selectCandidate(row) {
            if (row && row.addable) selectedKey.value = row.key;
        }

        async function addSelected() {
            const item = selectedCandidate();
            if (!item) return;
            const lines = [
                `添加：${item.name}`,
                `大小 ${formatBytes(item.size)}，做种 ${item.seeders} / 下载 ${item.leechers}，发布 ${item.age_hours} 小时`,
            ];
            if (item.evictions.length) {
                lines.push('将删除以下种子及文件来腾出空间：');
                item.evictions.forEach(e => lines.push(`· ${e.name}（第${e.tier}级，${e.reason}）`));
            }
            if (checkResult.value?.blockers?.length) {
                lines.push('注意：自动模式本轮会跳过（' + checkResult.value.blockers.join('；') + '），手动添加会忽略这些限制。');
            }
            try {
                await ElMessageBox.confirm(lines.map(escapeHtml).join('<br>'), '确认添加', {
                    type: 'warning', dangerouslyUseHTMLString: true, confirmButtonText: '确认添加',
                });
            } catch (e) {
                return;
            }
            adding.value = true;
            try {
                const res = await api.post('/api/seedbox/add', { site: item.site, torrent_id: item.torrent_id });
                ElMessage.success(`已添加：${res.name}`);
                checkDialog.value = false;
                await loadTorrents();
            } catch (e) {
                ElMessage.error(e.message || '添加失败');
                await loadCheck();
            } finally {
                adding.value = false;
            }
        }

        function escapeHtml(text) {
            return String(text).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
        }

        function isStopped(row) {
            return ['stoppedDL', 'stoppedUP', 'pausedDL', 'pausedUP'].includes(row.state);
        }

        function stageType(row) {
            return { downloading: 'primary', seeding: 'success', parked: 'warning' }[row.stage] || 'info';
        }

        function formatRatio(value) {
            return (value || 0).toFixed(2);
        }

        async function loadHealth() {
            try {
                health.value = await api.get('/api/config/health');
            } catch (e) {
                // 接口缺失或未登录时不阻断 Dashboard
            }
        }

        async function loadHistory(minutes) {
            try {
                const data = await api.get(`/api/history?minutes=${minutes}`);
                const plotData = [
                    {
                        x: data.timestamps,
                        y: data.upspeed.map(s => s / (1024 * 1024)),
                        type: 'scatter', mode: 'lines',
                        name: '上传速度 (MiB/s)',
                        line: { color: '#67c23a' },
                    },
                    {
                        x: data.timestamps,
                        y: data.dlspeed.map(s => s / (1024 * 1024)),
                        type: 'scatter', mode: 'lines',
                        name: '下载速度 (MiB/s)',
                        line: { color: '#409eff' },
                    },
                ];
                const layout = {
                    margin: { l: 50, r: 30, t: 30, b: 60 },
                    xaxis: { title: '时间', automargin: true },
                    yaxis: { title: '速度 (MiB/s)' },
                    legend: { orientation: 'h', y: 1.15 },
                };
                window.Plotly.newPlot('speedChart', plotData, layout, { responsive: true });
            } catch (e) {
                console.error('加载历史数据出错:', e);
            }
        }

        function selectRange(value) {
            selectedRange.value = value;
            loadHistory(value);
        }

        let statsTimer = null;
        let historyTimer = null;

        onMounted(() => {
            loadStats();
            loadTorrents();
            loadHistory(selectedRange.value);
            loadHealth();
            statsTimer = setInterval(() => { loadStats(); loadTorrents(); }, 10000);
            historyTimer = setInterval(() => loadHistory(selectedRange.value), 60000);
        });

        onUnmounted(() => {
            if (statsTimer) clearInterval(statsTimer);
            if (historyTimer) clearInterval(historyTimer);
            stopCheckPolling();
            if (window.Plotly) window.Plotly.purge('speedChart');
        });

        return {
            stats,
            torrents,
            totalActive,
            torrentLimits,
            torrentsError,
            busyHash,
            checkDialog,
            checking,
            adding,
            checkResult,
            checkError,
            selectedKey,
            runCheck,
            stopCheckPolling,
            selectCandidate,
            addSelected,
            runAction,
            removeTorrent,
            isStopped,
            stageType,
            formatRatio,
            selectedRange,
            health,
            timeOptions: TIME_OPTIONS,
            selectRange,
            formatBytes,
            formatSpeed,
            formatGiB,
            truncate,
        };
    },
    template: `
        <div>
            <el-alert
                v-if="!health.ok && health.missing?.length"
                type="warning"
                show-icon
                :closable="false"
                style="margin-bottom:16px;"
                title="配置不完整，刷流功能可能无法工作">
                <template #default>
                    <div>缺失字段：<el-tag v-for="m in health.missing" :key="m" type="warning" size="small" style="margin-right:4px;">{{ m }}</el-tag></div>
                    <router-link to="/config" style="color:#e6a23c;text-decoration:underline;">前往配置页填写 →</router-link>
                </template>
            </el-alert>

            <el-row :gutter="16">
                <el-col :xs="12" :sm="6" v-for="card in [
                    { label: '上传速度', unit: 'MiB/s', val: formatSpeed(stats.upspeed) },
                    { label: '下载速度', unit: 'MiB/s', val: formatSpeed(stats.dlspeed) },
                    { label: '种子数', unit: torrentLimits.max_total ? '上限 ' + torrentLimits.max_total : '', val: totalActive },
                    { label: '剩余空间', unit: 'GiB', val: formatGiB(stats.free_space) }
                ]" :key="card.label">
                    <el-card class="stat-card" shadow="hover">
                        <div class="stat-value">{{ card.val }}</div>
                        <div class="stat-label">
                            {{ card.label }}
                            <span class="speed-unit" v-if="card.unit">({{ card.unit }})</span>
                        </div>
                    </el-card>
                </el-col>
            </el-row>

            <el-card class="mt-4" shadow="hover" style="margin-top:16px;">
                <template #header>
                    <div style="display:flex;justify-content:space-between;align-items:center;">
                        <span>速度历史</span>
                        <el-radio-group :model-value="selectedRange" @update:model-value="selectRange" size="small">
                            <el-radio-button
                                v-for="opt in timeOptions"
                                :key="opt.value"
                                :label="opt.value">
                                {{ opt.label }}
                            </el-radio-button>
                        </el-radio-group>
                    </div>
                </template>
                <div id="speedChart"></div>
            </el-card>

            <el-card class="mt-4" shadow="hover" style="margin-top:16px;">
                <template #header>
                    <div style="display:flex;justify-content:space-between;align-items:center;">
                        <span>当前种子（实时）</span>
                        <span style="display:flex;align-items:center;gap:12px;">
                            <span style="color:#909399;font-size:12px;">
                                同时下载上限 {{ torrentLimits.max_downloading }} 个，每 10 秒刷新；自动检查每 15 分钟一次
                            </span>
                            <el-button type="primary" size="small" :loading="checking" @click="runCheck">立即检查</el-button>
                        </span>
                    </div>
                </template>
                <el-alert v-if="torrentsError" type="error" :closable="false" :title="torrentsError" style="margin-bottom:8px;" />
                <el-table :data="torrents" stripe size="small" row-key="hash">
                    <el-table-column type="expand">
                        <template #default="{ row }">
                            <div style="padding:4px 48px;line-height:1.9;color:#606266;">
                                <div>完整名称：{{ row.name }}</div>
                                <div>站点：{{ row.site }} #{{ row.torrent_id }}　qB 状态：{{ row.state }}</div>
                                <div>添加时间：{{ row.added_time }}　Free 截止：{{ row.free_end_time || '-' }}</div>
                                <div>已上传：{{ formatBytes(row.uploaded) }}　已下载：{{ formatBytes(row.downloaded) }}</div>
                                <div>做种/下载（全站）：{{ row.seeders_total }} / {{ row.leechers_total }}　已连接：{{ row.seeders }} / {{ row.leechers }}</div>
                                <div>保留策略：{{ row.keep_text }}</div>
                            </div>
                        </template>
                    </el-table-column>
                    <el-table-column label="名称" min-width="220">
                        <template #default="{ row }">
                            <el-tooltip :content="row.name" placement="top" :show-after="300">
                                <span>{{ truncate(row.name, 32) }}</span>
                            </el-tooltip>
                        </template>
                    </el-table-column>
                    <el-table-column label="状态" min-width="170">
                        <template #default="{ row }">
                            <el-tag :type="stageType(row)" size="small">{{ row.stage_text || row.state }}</el-tag>
                            <div v-if="row.tier !== null" style="color:#e6a23c;font-size:12px;">可释放 · 第{{ row.tier }}级</div>
                        </template>
                    </el-table-column>
                    <el-table-column label="进度" width="130">
                        <template #default="{ row }">
                            <el-progress :percentage="Math.floor(row.progress * 1000) / 10" :stroke-width="10" />
                            <div style="color:#909399;font-size:12px;">{{ formatBytes(row.size) }}</div>
                        </template>
                    </el-table-column>
                    <el-table-column label="分享率" width="80">
                        <template #default="{ row }">{{ formatRatio(row.ratio) }}</template>
                    </el-table-column>
                    <el-table-column label="上传/下载速度" width="130">
                        <template #default="{ row }">
                            ↑ {{ formatSpeed(row.upspeed) }}<br>↓ {{ formatSpeed(row.dlspeed) }} <span style="color:#909399;">MiB/s</span>
                        </template>
                    </el-table-column>
                    <el-table-column label="做种/下载" width="95">
                        <template #default="{ row }">{{ row.seeders_total }} / {{ row.leechers_total }}</template>
                    </el-table-column>
                    <el-table-column prop="free_end_time" label="Free 截止" width="140" />
                    <el-table-column label="操作" width="210" fixed="right">
                        <template #default="{ row }">
                            <el-button v-if="isStopped(row)" size="small" link type="primary" :loading="busyHash === row.hash" @click="runAction(row, 'start')">继续</el-button>
                            <el-button v-else size="small" link type="primary" :loading="busyHash === row.hash" @click="runAction(row, 'stop')">暂停</el-button>
                            <el-button size="small" link :disabled="busyHash === row.hash" @click="runAction(row, 'reannounce')">重新汇报</el-button>
                            <el-dropdown trigger="click" @command="(cmd) => removeTorrent(row, cmd === 'files')">
                                <el-button size="small" link type="danger" :disabled="busyHash === row.hash">删除</el-button>
                                <template #dropdown>
                                    <el-dropdown-menu>
                                        <el-dropdown-item command="files">删除种子和文件</el-dropdown-item>
                                        <el-dropdown-item command="keep">仅移除种子，保留文件</el-dropdown-item>
                                    </el-dropdown-menu>
                                </template>
                            </el-dropdown>
                        </template>
                    </el-table-column>
                    <template #empty>
                        <span style="color:#909399;">暂无种子</span>
                    </template>
                </el-table>
            </el-card>

            <el-dialog v-model="checkDialog" title="立即检查候选种子" width="1000px" top="6vh" @closed="stopCheckPolling">
                <div v-loading="checking && !checkResult" element-loading-text="正在计算候选种子…" style="min-height:160px;">
                    <el-alert v-if="checkError" type="error" :closable="false" :title="checkError" />
                    <template v-if="checkResult && !checkError">
                        <el-alert v-if="checkResult.refresh?.running" type="info" :closable="false" style="margin-bottom:8px;"
                            :title="'正在后台从站点抓取最新 FREE 种子（开始于 ' + checkResult.refresh.started_at + '），通常需要几分钟；下表先展示已有数据，完成后自动更新'" />
                        <el-alert v-else-if="checkResult.refresh?.error" type="warning" :closable="false" style="margin-bottom:8px;"
                            :title="'站点刷新失败：' + checkResult.refresh.error + '，下表为上次抓取的数据'" />
                        <el-alert v-else-if="checkResult.refresh?.finished_at" type="success" :closable="false" style="margin-bottom:8px;"
                            :title="'站点数据已于 ' + checkResult.refresh.finished_at + ' 刷新完成'" />
                        <el-alert v-if="checkResult.blockers.length" type="warning" :closable="false" style="margin-bottom:8px;"
                            title="自动模式本轮不会添加：">
                            <div v-for="b in checkResult.blockers" :key="b">· {{ b }}</div>
                            <div>你仍可手动选择并确认添加。</div>
                        </el-alert>
                        <div style="color:#606266;font-size:13px;margin-bottom:8px;">
                            检查时间 {{ checkResult.checked_at }}；当前 {{ checkResult.total_count }} 个种子（下载中 {{ checkResult.active_count }}），剩余空间 {{ formatBytes(checkResult.free_space) }}；
                            符合条件 {{ checkResult.candidate_count }} 个（发布 ≤ {{ checkResult.rules.max_age_hours }} 小时，做种 ≥ {{ checkResult.rules.min_seeders }}，下载 ≥ {{ checkResult.rules.min_leechers }}，下载 ≥ 做种 × {{ checkResult.rules.min_leecher_seeder_ratio }}，FREE 剩余 ≥ {{ checkResult.rules.min_free_remaining_hours }} 小时，大小 ≤ {{ formatBytes(checkResult.rules.torrent_max_size) }}）
                        </div>
                        <el-table :data="checkResult.candidates" size="small" max-height="460" highlight-current-row
                            @row-click="selectCandidate" :row-style="({ row }) => row.addable ? 'cursor:pointer' : 'color:#c0c4cc'">
                            <el-table-column width="46">
                                <template #default="{ row }">
                                    <el-radio :model-value="selectedKey" :value="row.key" :label="row.key" :disabled="!row.addable" @change="selectedKey = row.key"><span></span></el-radio>
                                </template>
                            </el-table-column>
                            <el-table-column prop="rank" label="排名" width="56" />
                            <el-table-column label="名称" min-width="230">
                                <template #default="{ row }">
                                    <el-tooltip :content="row.name" placement="top" :show-after="300">
                                        <span>{{ truncate(row.name, 34) }}</span>
                                    </el-tooltip>
                                    <el-tag v-if="row.key === checkResult.recommended" type="success" size="small" style="margin-left:4px;">推荐</el-tag>
                                </template>
                            </el-table-column>
                            <el-table-column label="大小" width="95">
                                <template #default="{ row }">{{ formatBytes(row.size) }}</template>
                            </el-table-column>
                            <el-table-column label="做种/下载" width="85">
                                <template #default="{ row }">{{ row.seeders }} / {{ row.leechers }}</template>
                            </el-table-column>
                            <el-table-column label="发布" width="80">
                                <template #default="{ row }">{{ row.age_hours }} 小时前</template>
                            </el-table-column>
                            <el-table-column prop="free_end_time" label="Free 截止" width="135" />
                            <el-table-column label="添加影响" min-width="200">
                                <template #default="{ row }">
                                    <span v-if="!row.addable" style="color:#f56c6c;">{{ row.note }}</span>
                                    <span v-else-if="!row.evictions.length" style="color:#67c23a;">空间足够，直接添加</span>
                                    <span v-else style="color:#e6a23c;">需删除 {{ row.evictions.length }} 个可释放种子：{{ row.evictions.map(e => e.name).join('、') }}</span>
                                </template>
                            </el-table-column>
                            <template #empty>
                                <span style="color:#909399;">当前没有符合条件的 FREE 新种</span>
                            </template>
                        </el-table>
                    </template>
                </div>
                <template #footer>
                    <el-button @click="runCheck" :loading="checking || checkResult?.refresh?.running">重新检查</el-button>
                    <el-button @click="checkDialog = false">关闭</el-button>
                    <el-button type="primary" :disabled="!selectedKey || checking" :loading="adding" @click="addSelected">添加所选种子</el-button>
                </template>
            </el-dialog>
        </div>
    `,
});
