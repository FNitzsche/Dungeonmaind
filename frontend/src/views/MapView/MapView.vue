<script setup lang="ts">
import { computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { mapSample } from '@/fixtures/mapSample'
import { useMapStore } from '@/stores/map'
import { normalizeLocationName } from '@/utils/locationName'
import MapGraph from './components/MapGraph.vue'

type LocationMatch = { status: 'found'; nodeId: string } | { status: 'missing' | 'ambiguous' }

const router = useRouter()
const route = useRoute()
const mapStore = useMapStore()
const sampleMode = computed(() => route.query.demo === 'sample')
const busy = computed(() => mapStore.loading || mapStore.generating)
const displayedMap = computed(() => (sampleMode.value ? mapSample : mapStore.mapData))
const requestedLocation = computed(() => {
  const location = route.query.location
  return !sampleMode.value && typeof location === 'string' ? location.trim() : ''
})
const locationMatch = computed<LocationMatch | undefined>(() => {
  const requestedName = normalizeLocationName(requestedLocation.value)
  const nodes = mapStore.mapData?.nodes
  if (!requestedName || !nodes || busy.value || mapStore.error) return

  const canonicalMatches = nodes.filter(({ name }) => normalizeLocationName(name) === requestedName)
  const matches = canonicalMatches.length
    ? canonicalMatches
    : nodes.filter(({ aliases }) =>
        aliases?.some((alias) => normalizeLocationName(alias) === requestedName),
      )

  if (matches.length > 1) return { status: 'ambiguous' }
  const [node] = matches
  return node ? { status: 'found', nodeId: node.id } : { status: 'missing' }
})
const generatedWithoutPlaces = computed(
  () =>
    !sampleMode.value &&
    !!mapStore.mapData?.generated_at &&
    mapStore.mapData.source_segment_count > 0 &&
    !mapStore.mapData.nodes.length &&
    !mapStore.mapData.edges.length,
)
const sourceEventCount = computed(() => mapStore.mapData?.source_segment_count ?? 0)

// Explicit URL opt-in permits opening the demo without requesting /map.
// Sample data never enters the Pinia store or the API client.
watch(
  sampleMode,
  (sample) => {
    if (!sample) void mapStore.loadMap()
  },
  { immediate: true },
)

function setSampleMode(sample: boolean): void {
  if (busy.value) return
  const query = { ...route.query }
  if (sample) query.demo = 'sample'
  else delete query.demo
  void router.replace({ name: 'map', query })
}
</script>

<template>
  <main class="map-page">
    <header class="map-header">
      <button type="button" class="back-button" @click="router.push({ name: 'home' })">
        ← Back to session
      </button>
      <h1>Campaign Map</h1>
      <button
        type="button"
        class="generate-button"
        :disabled="busy || sampleMode"
        @click="mapStore.generateMap"
      >
        {{ mapStore.generating ? 'Generating…' : 'Generate Map' }}
      </button>
    </header>

    <section class="mode-panel" aria-label="Map data mode">
      <template v-if="sampleMode">
        <p><strong>Sample demo with fictional locations and evidence.</strong></p>
        <button type="button" :disabled="busy" @click="setSampleMode(false)">
          Use session data
        </button>
      </template>
      <template v-else>
        <p>Current session</p>
        <button type="button" :disabled="busy" @click="setSampleMode(true)">
          Show sample demo
        </button>
      </template>
    </section>

    <p
      v-if="locationMatch?.status === 'missing' || locationMatch?.status === 'ambiguous'"
      class="status-panel"
      role="status"
    >
      <template v-if="locationMatch.status === 'ambiguous'">
        More than one location on the campaign map matches “{{ requestedLocation }}”.
        Choose a location from the map index.
      </template>
      <template v-else>
        “{{ requestedLocation }}” was not found on the current campaign map.
      </template>
    </p>

    <section v-if="!sampleMode && busy" class="status-panel" role="status" aria-live="polite">
      {{ mapStore.generating ? 'Generating the geographic map…' : 'Loading the geographic map…' }}
    </section>

    <section
      v-else-if="!sampleMode && mapStore.error && mapStore.errorSource === 'generate'"
      class="status-panel error-panel"
      role="alert"
    >
      <h2>Could not generate the map</h2>
      <p>{{ mapStore.error }}</p>
      <div class="empty-actions">
        <p>If the backend is running, make sure the timeline has been generated first.</p>
        <button type="button" @click="mapStore.generateMap">Retry generating</button>
      </div>
    </section>

    <section
      v-else-if="!sampleMode && mapStore.error"
      class="status-panel error-panel"
      role="alert"
    >
      <h2>Could not retrieve the geographic map</h2>
      <p>{{ mapStore.error }}</p>
      <button type="button" @click="mapStore.loadMap">Retry loading</button>
      <p>You can also choose Show sample demo to preview invented data.</p>
    </section>

    <section v-else-if="generatedWithoutPlaces" class="status-panel">
      <h2>No places found</h2>
      <div class="empty-actions">
        <p>
          The map was generated from {{ sourceEventCount }} timeline
          {{ sourceEventCount === 1 ? 'event' : 'events' }}, but no places were found.
        </p>
        <RouterLink class="button-link" :to="{ name: 'timeline' }">Go to the timeline</RouterLink>
      </div>
    </section>

    <section
      v-else-if="!displayedMap || (!displayedMap.nodes.length && !displayedMap.edges.length)"
      class="status-panel"
    >
      <h2>No geographic map yet</h2>
      <p>The map is built from your session's timeline events. To create it:</p>
      <div class="empty-actions">
        <ol class="empty-steps">
          <li>Record or upload a session's audio.</li>
          <li>Generate the timeline on the Timeline page.</li>
          <li>Come back here and click Generate Map.</li>
        </ol>
        <RouterLink class="button-link" :to="{ name: 'timeline' }">Go to the timeline</RouterLink>
      </div>
    </section>

    <section
      v-else
      class="data-panel"
      :aria-label="sampleMode ? 'Sample map data' : 'Session map data'"
    >
      <p class="map-summary">
        {{ displayedMap.nodes.length }} locations · {{ displayedMap.edges.length }} relationships ·
        {{ displayedMap.source_segment_count }} source segments
      </p>
      <MapGraph
        :key="sampleMode ? 'sample' : 'session'"
        :data="displayedMap"
        :location-request="locationMatch?.status === 'found' ? locationMatch : undefined"
      >
        <template v-if="!sampleMode" #location-actions="{ location }">
          <RouterLink
            v-if="location.name.trim()"
            class="button-link"
            :to="{
              name: 'timeline',
              query: location.source_event_ids?.length
                ? { location: location.name, eventId: location.source_event_ids }
                : { location: location.name },
            }"
          >
            View timeline events
          </RouterLink>
        </template>
      </MapGraph>
    </section>
  </main>
</template>

<style src="@/assets/styles.css"></style>

<style scoped>
.map-page {
  width: min(1160px, calc(100% - 2rem));
  margin: 1.5rem auto;
  padding-bottom: 1.5rem;
  box-sizing: border-box;
}

.map-header {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 1rem;
  padding: 1rem 1.25rem;
  border: 1px solid #b98e5c;
  border-radius: 8px;
  background: #4e3022;
  color: #fff5d4;
  box-shadow: 0 8px 30px rgba(26, 14, 2, 0.38);
}

.map-header h1 {
  padding: 0;
  margin: 0;
  text-align: left;
  color: inherit;
}

.map-page p {
  line-height: 1.5;
  overflow-wrap: anywhere;
}

button,
.button-link {
  padding: 0.7rem 1rem;
  border: 1px solid #a67747;
  border-radius: 5px;
  color: #fff5d4;
  background: #63432d;
  cursor: pointer;
  font-family: 'MedievalSharp', cursive;
}

.generate-button {
  background: #853c29;
}

button:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

button:enabled:hover,
.button-link:hover {
  filter: brightness(1.08);
}

button:focus-visible {
  outline: 3px solid #f2df9e;
  outline-offset: 2px;
}

.mode-panel,
.status-panel,
.data-panel {
  margin-top: 0.75rem;
  padding: 1rem;
  border: 1px solid #a77b4e;
  border-radius: 8px;
  color: #422918;
  background: #e9d3ab;
}

.mode-panel {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.65rem;
}

.mode-panel p {
  margin: 0;
}

.map-summary {
  margin: 0 0 0.7rem;
  font-size: 0.9rem;
}

.status-panel {
  text-align: center;
}

.error-panel {
  color: #7d1d18;
}

.empty-actions {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.75rem;
}

.empty-steps {
  margin: 0;
  text-align: left;
  line-height: 1.5;
}

.button-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
  min-height: 44px;
  font-size: 0.8333rem;
  text-decoration: none;
}

.button-link:focus-visible {
  outline: 3px solid #422918;
  outline-offset: 2px;
}

@media (max-width: 760px) {
  .map-page {
    width: calc(100% - 1.25rem);
    margin-top: 0.65rem;
  }

  .map-header {
    grid-template-columns: minmax(0, 1fr) auto;
    padding: 0.75rem;
  }

  .map-header h1 {
    grid-row: 1;
    grid-column: 1 / -1;
    font-size: 1.65rem;
  }

  .data-panel {
    padding: 0.65rem;
  }
}
</style>
