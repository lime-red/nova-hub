<script setup lang="ts">
// Turnaround per board over time, for BRE and FE (#185): one median line per
// board, so a spike or a slow board stands out against the others. Pick one
// board to see its daily min-max band too. IB reports its own round trip on
// the member status instead.
import { computed, onMounted, ref, watch } from 'vue'
import { Line } from 'vue-chartjs'
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  LineElement,
  PointElement,
  Filler,
  Tooltip,
  Legend,
  type TooltipItem,
} from 'chart.js'
import {
  leaguesApi,
  type TurnaroundMeasure,
  type TurnaroundResponse,
  type TurnaroundSeries,
} from '@/services/api'

ChartJS.register(CategoryScale, LinearScale, LineElement, PointElement, Filler, Tooltip, Legend)

const props = defineProps<{ leagueId: number }>()

const MEASURES: { value: TurnaroundMeasure; label: string; help: string }[] = [
  { value: 'journey', label: 'Op and attack turnaround',
    help: 'From an op, trade deal or attack reaching the hub to its result reaching the hub, '
      + 'credited to the target board, whose game answered. Only when players are fighting.' },
  { value: 'cycle', label: 'Game cycle',
    help: "The gap between a board's Recon Updates reaching the hub's game: how often its "
      + 'maintenance runs and sends.' },
  { value: 'pickup', label: 'Pickup delay',
    help: 'How long a packet waited at the hub before its board downloaded it: how often '
      + 'its client polls.' },
]
const WINDOWS = [7, 30, 90, 180]

// Categorical slots, fixed per board index so a board keeps its colour
// whichever boards are shown. Validated (dataviz validate_palette, light):
// CVD and normal-vision separation pass; four slots are under 3:1 against
// white, so the table below the chart carries every value as text.
const SLOTS = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']
const OTHER = '#8a8a8a'
function colour(index: number): string {
  return SLOTS[index - 2] ?? OTHER
}

const measure = ref<TurnaroundMeasure>('journey')
const days = ref(30)
const board = ref<number | null>(null)
const data = ref<TurnaroundResponse | null>(null)
const failed = ref<string | null>(null)

// Only the newest request may fill the chart: since #369 the hub answers them
// in parallel, so a slow 180-day journey asked for first can land after the
// 7-day pickup that replaced it (#397 F3).
let generation = 0

async function load() {
  const mine = ++generation
  const id = props.leagueId
  data.value = null
  failed.value = null
  try {
    const r = await leaguesApi.turnaround(id, measure.value, days.value)
    if (mine !== generation || id !== props.leagueId) return
    data.value = r.data
    if (board.value !== null && !r.data.series.some((s) => s.bbs_index === board.value)) {
      board.value = null
    }
  } catch (e: unknown) {
    if (mine !== generation || id !== props.leagueId) return
    const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail
    failed.value = detail ?? 'Could not load turnaround'
  }
}

onMounted(load)
watch(() => [props.leagueId, measure.value, days.value], load)

function boardLabel(s: TurnaroundSeries): string {
  const idx = s.bbs_index.toString(16).toUpperCase().padStart(2, '0')
  return s.bbs_name ? `${idx} ${s.bbs_name}` : `BBS ${idx}`
}

// The table's ">3 days" heading: whole days, not fmt's "3.0 days".
const ceilingLabel = computed(() => {
  const d = (data.value?.ceiling_minutes ?? 0) / 1440
  return `${Number.isInteger(d) ? d : d.toFixed(1)} ${d === 1 ? 'day' : 'days'}`
})

function fmt(mins: number | null | undefined): string {
  if (mins == null) return '-'
  if (mins < 90) return `${mins < 10 ? mins.toFixed(1) : Math.round(mins)} min`
  if (mins < 48 * 60) return `${(mins / 60).toFixed(1)} h`
  return `${(mins / 1440).toFixed(1)} days`
}

// One unit for the whole y-axis, picked from the tallest value plotted, with
// round steps in that unit: mixing units on one axis (min, h and days) reads
// as a different scale on every line.
const UNITS = [
  { div: 1, name: 'min', upTo: 90 },
  { div: 60, name: 'h', upTo: 48 * 60 },
  { div: 1440, name: 'days', upTo: Infinity },
]

function niceStep(raw: number): number {
  const p = 10 ** Math.floor(Math.log10(raw))
  const f = raw / p
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p
}

const yAxis = computed(() => {
  let top = 0
  for (const s of shown.value) {
    for (const d of s.days) top = Math.max(top, board.value !== null ? d.max : d.median)
  }
  const unit = UNITS.find((u) => top < u.upTo) ?? UNITS[UNITS.length - 1]
  const step = niceStep(Math.max(top / unit.div, 1e-6) / 5) * unit.div
  return { unit, step }
})

// A day with no sample either side has no line to sit on: give it a dot, or
// it does not show at all.
function radii(values: (number | null)[]): number[] {
  return values.map((v, i) => (v != null && values[i - 1] == null && values[i + 1] == null ? 3 : 0))
}

// Every UTC day of the window, so a day with no samples is a gap, not a joined line.
const labels = computed(() => {
  const out: string[] = []
  const end = new Date()
  for (let i = days.value - 1; i >= 0; i--) {
    const d = new Date(Date.UTC(end.getUTCFullYear(), end.getUTCMonth(), end.getUTCDate() - i))
    out.push(d.toISOString().slice(0, 10))
  }
  return out
})

const shown = computed(() =>
  (data.value?.series ?? []).filter((s) => board.value === null || s.bbs_index === board.value))

function byDate(s: TurnaroundSeries) {
  return new Map(s.days.map((d) => [d.date, d]))
}

const chartData = computed(() => {
  const datasets = []
  for (const s of shown.value) {
    const at = byDate(s)
    const c = colour(s.bbs_index)
    if (board.value !== null) {
      // The min-max band: max fills down to min (the dataset after it).
      datasets.push({
        label: 'max', data: labels.value.map((l) => at.get(l)?.max ?? null),
        borderWidth: 0, pointRadius: 0, pointHitRadius: 0, fill: '+1',
        backgroundColor: `${c}33`, spanGaps: false, band: true,
      })
      datasets.push({
        label: 'min', data: labels.value.map((l) => at.get(l)?.min ?? null),
        borderWidth: 0, pointRadius: 0, pointHitRadius: 0, fill: false, spanGaps: false, band: true,
      })
    }
    const medians = labels.value.map((l) => at.get(l)?.median ?? null)
    datasets.push({
      label: boardLabel(s),
      data: medians,
      borderColor: c, backgroundColor: c, borderWidth: 2,
      pointRadius: radii(medians), pointHoverRadius: 4, pointHitRadius: 8,
      pointHoverBorderColor: '#ffffff', pointHoverBorderWidth: 2,
      spanGaps: false, tension: 0, board: s,
    })
  }
  return { labels: labels.value, datasets }
})

type DS = { band?: boolean; board?: TurnaroundSeries }

const chartOptions = computed(() => ({
  responsive: true,
  maintainAspectRatio: false,
  animation: false as const,
  interaction: { mode: 'index' as const, intersect: false },
  plugins: {
    legend: {
      position: 'bottom' as const,
      labels: {
        boxWidth: 12, boxHeight: 2, padding: 12, color: '#374151',
        filter: (item: { datasetIndex?: number }) =>
          !(chartData.value.datasets[item.datasetIndex ?? 0] as DS).band,
      },
    },
    tooltip: {
      filter: (item: TooltipItem<'line'>) => !(item.dataset as DS).band && item.raw != null,
      itemSort: (a: TooltipItem<'line'>, b: TooltipItem<'line'>) =>
        (b.raw as number) - (a.raw as number),
      callbacks: {
        label: (item: TooltipItem<'line'>) => {
          const s = (item.dataset as DS).board
          const d = s ? byDate(s).get(item.label) : undefined
          if (!s || !d) return ''
          const range = d.n > 1 ? `, ${fmt(d.min)}–${fmt(d.max)}` : ''
          return ` ${boardLabel(s)}: ${fmt(d.median)} median${range} (${d.n})`
        },
      },
    },
  },
  scales: {
    x: {
      grid: { display: false },
      ticks: { color: '#6b7280', maxRotation: 0, autoSkip: true, maxTicksLimit: 8,
               callback: (_: unknown, i: number) => labels.value[i]?.slice(5) },
    },
    y: {
      beginAtZero: true,
      grid: { color: '#eef0f3' },
      border: { display: false },
      ticks: {
        color: '#6b7280', stepSize: yAxis.value.step,
        callback: (v: number | string) =>
          `${+(Number(v) / yAxis.value.unit.div).toFixed(2)} ${yAxis.value.unit.name}`,
      },
    },
  },
}))

const help = computed(() => MEASURES.find((m) => m.value === measure.value)?.help ?? '')
const empty = computed(() => data.value !== null && !data.value.series.some((s) => s.n > 0))
</script>

<template>
  <div class="card mt-4">
    <div class="card-header turnaround-header">
      <h3>Turnaround</h3>
      <div class="turnaround-filters">
        <select v-model="measure" aria-label="Measure">
          <option v-for="m in MEASURES" :key="m.value" :value="m.value">{{ m.label }}</option>
        </select>
        <select v-model.number="days" aria-label="Window">
          <option v-for="w in WINDOWS" :key="w" :value="w">Last {{ w }} days</option>
        </select>
        <select v-model="board" aria-label="Board">
          <option :value="null">All boards</option>
          <option v-for="s in data?.series ?? []" :key="s.bbs_index" :value="s.bbs_index">
            {{ boardLabel(s) }} (with range)
          </option>
        </select>
      </div>
    </div>
    <div class="card-body">
      <p class="text-muted turnaround-help">
        {{ help }} Daily median per board, UTC days{{ board !== null ? '; the band is the day\'s fastest to slowest' : '' }}.
      </p>
      <div v-if="failed" class="text-muted">{{ failed }}</div>
      <div v-else-if="data === null" class="text-muted">Loading…</div>
      <div v-else-if="empty" class="text-muted">Nothing to measure in the last {{ days }} days.</div>
      <template v-else>
        <div class="turnaround-chart">
          <Line :data="chartData" :options="chartOptions" />
        </div>
        <table class="table turnaround-table">
          <thead>
            <tr><th>Board</th><th>Median</th><th>Samples</th><th>Days with samples</th>
              <th title="Samples longer than this are counted here, not plotted: a board that was off rather than slow">&gt;{{ ceilingLabel }}</th></tr>
          </thead>
          <tbody>
            <tr v-for="s in data.series" :key="s.bbs_index">
              <td><span class="swatch" :style="{ background: colour(s.bbs_index) }"></span>{{ boardLabel(s) }}</td>
              <td>{{ fmt(s.median) }}</td>
              <td>{{ s.n }}</td>
              <td>{{ s.days.length }}</td>
              <td>{{ s.dropped || '' }}</td>
            </tr>
          </tbody>
        </table>
      </template>
    </div>
  </div>
</template>

<style scoped>
.turnaround-header {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  justify-content: space-between;
}
.turnaround-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.turnaround-filters select {
  width: auto;
  max-width: 100%;
}
.turnaround-help {
  font-size: 0.85rem;
  margin-bottom: 0.75rem;
}
.turnaround-chart {
  height: 300px;
  position: relative;
}
.turnaround-table {
  margin-top: 1rem;
  font-size: 0.85rem;
}
.swatch {
  display: inline-block;
  width: 12px;
  height: 2px;
  margin-right: 6px;
  vertical-align: middle;
}
</style>
