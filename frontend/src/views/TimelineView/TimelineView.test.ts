import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'

import { fetchMap, generateMap } from '@/api/mapAPI'
import { fetchTimelineEvents, generateTimeline, type TimelineEvent } from '@/api/timelineAPI'
import MapView from '@/views/MapView/MapView.vue'
import TimelineView from './TimelineView.vue'

vi.mock('@/api/mapAPI')
vi.mock('@/api/timelineAPI')

const location = 'Café & Old Keep'
const initialUrl = '/timeline?location=Caf%C3%A9+%26+Old+Keep&view=chronicle'

function event(
  title: string,
  locations: string[],
  category: TimelineEvent['category'] = 'travel',
): TimelineEvent {
  return {
    id: title,
    title,
    description: `The party talked about ${location}.`,
    category,
    start_time: 0,
    end_time: 30,
    locations,
    speakers: [],
    temporal_entities: [],
    source_segments: [],
    created_automatically: true,
    created_at: '',
    updated_at: '',
  }
}

const events = [
  event('Arrival', ['Elsewhere', '  CAFE\u0301  &\t OLD KEEP ']),
  event('Departure', [location]),
  event('Parley', [location], 'dialogue'),
  event(`Arrival near ${location}`, [`${location} Annex`]),
  event('Campfire', []),
]

let wrapper: VueWrapper

async function openPage(url: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/map', name: 'map', component: MapView },
      { path: '/timeline', name: 'timeline', component: TimelineView },
    ],
  })

  await router.push(url)
  wrapper = mount(RouterView, { global: { plugins: [createPinia(), router] } })
  await flushPromises()
  return router
}

function visibleTitles(): string[] {
  return wrapper.findAll('.timeline-row h3').map((heading) => heading.text())
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(fetchTimelineEvents).mockResolvedValue({ events, total: events.length })
  vi.mocked(fetchMap).mockResolvedValue({
    nodes: [{ id: 'keep', name: location, mentions: 2, first_seen: 0, last_seen: 30 }],
    edges: [],
    source_segment_count: events.length,
  })
})

afterEach(() => wrapper?.unmount())

describe('timeline location filter', () => {
  it('opens the selected session location on the timeline and restores it from the URL', async () => {
    const router = await openPage('/map')
    await wrapper.get('.index-list button').trigger('click')
    const link = wrapper.get('.details-panel a')
    expect(link.text()).toBe('View timeline events')
    await link.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.query.location).toBe(location)
    expect(router.currentRoute.value.query.eventId).toBeUndefined()
    expect(visibleTitles()).toEqual(['Arrival', 'Departure', 'Parley'])

    const url = router.currentRoute.value.fullPath
    router.back()
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('map')
    router.forward()
    await flushPromises()
    expect(visibleTitles()).toEqual(['Arrival', 'Departure', 'Parley'])

    wrapper.unmount()
    await openPage(url)
    expect(wrapper.get('.location-filter').text()).toContain(location)
    expect(visibleTitles()).toEqual(['Arrival', 'Departure', 'Parley'])
    expect(generateMap).not.toHaveBeenCalled()
    expect(generateTimeline).not.toHaveBeenCalled()
  })

  it('combines exact location matching with category and search and supports clearing either way', async () => {
    const router = await openPage(initialUrl)
    expect(visibleTitles()).toEqual(['Arrival', 'Departure', 'Parley'])
    await wrapper.get('select').setValue('travel')
    expect(visibleTitles()).toEqual(['Arrival', 'Departure'])
    await wrapper.get('input[type="search"]').setValue('arrival')
    expect(visibleTitles()).toEqual(['Arrival'])

    await wrapper.get('.location-filter button').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ view: 'chronicle' })
    expect(wrapper.find('.location-filter').exists()).toBe(false)
    expect(visibleTitles()).toEqual(['Arrival', `Arrival near ${location}`])

    router.back()
    await flushPromises()
    expect(visibleTitles()).toEqual(['Arrival'])
    await wrapper.get('.timeline-controls > .clear-button').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ view: 'chronicle' })
    expect(wrapper.find('.location-filter').exists()).toBe(false)
    expect(visibleTitles()).toEqual(events.map(({ title }) => title))
    expect(fetchTimelineEvents).toHaveBeenCalledTimes(1)
    expect(generateTimeline).not.toHaveBeenCalled()
  })

  it.each([
    { situation: 'no events at that location', sessionEvents: events },
    { situation: 'an empty timeline', sessionEvents: [] },
  ])(
    'shows the selected location in the empty state with $situation',
    async ({ sessionEvents }) => {
      vi.mocked(fetchTimelineEvents).mockResolvedValue({
        events: sessionEvents,
        total: sessionEvents.length,
      })
      await openPage('/timeline?location=Unknown+Keep')
      expect(wrapper.get('.empty-state').text()).toContain(
        'No events match the active filters for Unknown Keep.',
      )
      expect(wrapper.get('.location-filter').text()).toContain('Unknown Keep')
      expect(generateTimeline).not.toHaveBeenCalled()
    },
  )
})

describe('timeline source event filter', () => {
  it('uses the legacy location filter when the saved node has an empty source ID list', async () => {
    vi.mocked(fetchMap).mockResolvedValue({
      nodes: [{
        id: 'keep', name: location, mentions: 2, first_seen: 0, last_seen: 30,
        source_event_ids: [],
      }],
      edges: [],
      source_segment_count: events.length,
    })
    const router = await openPage('/map')
    await wrapper.get('.index-list button').trigger('click')
    await wrapper.get('.details-panel a').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ location })
    expect(visibleTitles()).toEqual(['Arrival', 'Departure', 'Parley'])
  })

  it('prefers source IDs through navigation, refresh, history, and filter clearing', async () => {
    const sourceIds = ['Arrival', 'Parley', 'Campfire']
    vi.mocked(fetchMap).mockResolvedValue({
      nodes: [{
        id: 'keep', name: location, mentions: 3, first_seen: 0, last_seen: 30,
        source_event_ids: sourceIds,
      }],
      edges: [],
      source_segment_count: events.length,
    })
    const router = await openPage('/map')
    await wrapper.get('.index-list button').trigger('click')
    await wrapper.get('.details-panel a').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.query).toEqual({ location, eventId: sourceIds })
    expect(visibleTitles()).toEqual(sourceIds)

    const refreshedUrl = router.currentRoute.value.fullPath
    wrapper.unmount()
    const refreshedRouter = await openPage(refreshedUrl)
    expect(wrapper.get('.location-filter').text()).toContain(`Map source events for ${location}`)
    expect(visibleTitles()).toEqual(sourceIds)
    await wrapper.get('select').setValue('travel')
    expect(visibleTitles()).toEqual(['Arrival', 'Campfire'])
    await wrapper.get('input[type="search"]').setValue('arrival')
    expect(visibleTitles()).toEqual(['Arrival'])

    await wrapper.get('.location-filter button').trigger('click')
    await flushPromises()
    expect(refreshedRouter.currentRoute.value.query).toEqual({})
    expect(visibleTitles()).toEqual(['Arrival', `Arrival near ${location}`])
    refreshedRouter.back()
    await flushPromises()
    expect(visibleTitles()).toEqual(['Arrival'])
    refreshedRouter.forward()
    await flushPromises()
    expect(visibleTitles()).toEqual(['Arrival', `Arrival near ${location}`])
    refreshedRouter.back()
    await flushPromises()
    await wrapper.get('.timeline-controls > .clear-button').trigger('click')
    await flushPromises()
    expect(visibleTitles()).toEqual(events.map(({ title }) => title))
    expect(generateMap).not.toHaveBeenCalled()
    expect(generateTimeline).not.toHaveBeenCalled()
  })

  it('reports absent IDs while showing only available source events', async () => {
    await openPage(`${initialUrl}&eventId=Arrival&eventId=stale&eventId=Arrival`)
    expect(visibleTitles()).toEqual(['Arrival'])
    expect(wrapper.get('.location-filter [role="status"]').text()).toContain(
      'Some linked source events are missing',
    )
    await wrapper.get('select').setValue('dialogue')
    expect(wrapper.get('.empty-state').text()).toContain('No linked source events match')
  })

  it.each([
    ['&eventId=stale', 'None of the linked source events are available'],
    ['&eventId=', 'This map link contains no source event IDs'],
  ])('shows an explicit empty state for %s without using the location name', async (query, message) => {
    await openPage(initialUrl + query)
    expect(visibleTitles()).toEqual([])
    expect(wrapper.get('.empty-state').text()).toContain(message)
  })
})

describe('timeline links to the campaign map', () => {
  it('links each detected location and restores the requested unplaced location from the URL', async () => {
    vi.mocked(fetchMap).mockResolvedValue({
      nodes: [
        { id: 'keep', name: location, mentions: 2, first_seen: 0, last_seen: 30 },
        { id: 'elsewhere', name: 'Elsewhere', mentions: 1, first_seen: 5, last_seen: 5 },
      ],
      edges: [],
      source_segment_count: events.length,
    })
    const router = await openPage('/timeline')
    await wrapper.get('[aria-label="Open details for Arrival"]').trigger('click')

    const links = Array.from(document.querySelectorAll<HTMLAnchorElement>('[role="dialog"] a'))
    expect(links.map((link) => link.textContent?.trim())).toEqual([
      'Elsewhere',
      'CAFE\u0301  &\t OLD KEEP',
    ])
    const destinations = links.map((link) => router.resolve(link.getAttribute('href')!))
    expect(destinations.map(({ path, query }) => [path, query.location])).toEqual([
      ['/map', 'Elsewhere'],
      ['/map', 'CAFE\u0301  &\t OLD KEEP'],
    ])
    links[1]!.click()
    await flushPromises()

    const selectedLocation = () => wrapper.get('.details-panel h3').text()
    expect(router.currentRoute.value.name).toBe('map')
    expect(selectedLocation()).toBe(location)
    expect(wrapper.get('[aria-label="Unplaced locations"] [aria-pressed="true"]').text()).toBe(
      location,
    )
    expect(wrapper.get('.details-panel a').text()).toBe('View timeline events')

    const url = router.currentRoute.value.fullPath
    router.back()
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('timeline')
    router.forward()
    await flushPromises()
    expect(selectedLocation()).toBe(location)

    await router.push(destinations[0]!.fullPath)
    expect(selectedLocation()).toBe('Elsewhere')
    router.back()
    await flushPromises()
    expect(selectedLocation()).toBe(location)
    router.forward()
    await flushPromises()
    expect(selectedLocation()).toBe('Elsewhere')

    wrapper.unmount()
    await openPage(url)
    expect(selectedLocation()).toBe(location)
    expect(generateMap).not.toHaveBeenCalled()
    expect(generateTimeline).not.toHaveBeenCalled()
  })
})
