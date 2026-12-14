import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { reactive } from 'vue'

import { fetchMap, generateMap, parseMapData } from '@/api/mapAPI'
import { mapSample } from '@/fixtures/mapSample'
import { useMapStore } from '@/stores/map'
import { useSessionStore } from '@/stores/session'
import MapView from './MapView.vue'

const route = reactive<{ query: Record<string, string> }>({ query: {} })
const { push, replace } = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }))
vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push, replace }),
}))

vi.mock('cytoscape', async (importOriginal) => {
  const { default: cytoscape } = await importOriginal<{ default: typeof import('cytoscape') }>()
  return {
    default: (options: import('cytoscape').CytoscapeOptions) =>
      cytoscape({
        ...options,
        container: undefined,
        headless: true,
        layout: { name: 'preset' },
      }),
  }
})

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  vi.stubGlobal('sessionStorage', { getItem: () => null })
  vi.stubGlobal('localStorage', { getItem: () => null })
  setActivePinia(createPinia())
  vi.stubGlobal('fetch', fetchMock)
  fetchMock.mockReset()
  route.query = {}
  push.mockReset()
  replace.mockReset().mockImplementation(({ query }) => {
    route.query = query
  })
})

afterEach(() => vi.unstubAllGlobals())

describe('map API boundary', () => {
  it('uses the dynamic backend URL, GET and bodyless POST', async () => {
    const session = useSessionStore()
    session.backendUrl = 'http://first.example'
    fetchMock.mockImplementation(async () => Response.json(mapSample))
    await expect(fetchMap()).resolves.toEqual(mapSample)
    session.backendUrl = 'http://second.example'
    await expect(generateMap()).resolves.toEqual(mapSample)
    expect(fetchMock.mock.calls).toEqual([
      ['http://first.example/map', { method: 'GET' }],
      ['http://second.example/map/generate', { method: 'POST' }],
    ])
  })

  it('accepts an empty map and rejects unfinalized or malformed schema', () => {
    expect(parseMapData({ nodes: [], edges: [], source_segment_count: 0 }).nodes).toEqual([])
    for (const data of [
      null,
      { map: mapSample },
      { ...mapSample, nodes: [{}] },
      { ...mapSample, edges: [{ ...mapSample.edges[0], relation: 'unknown' }] },
    ]) {
      expect(() => parseMapData(data)).toThrow('unsupported map format')
    }
  })

  it('passes generated_at through only when present and rejects other types', () => {
    const empty = { nodes: [], edges: [], source_segment_count: 0 }
    expect(parseMapData({ ...empty, generated_at: '2026-11-30T10:00:00+00:00' }).generated_at).toBe(
      '2026-11-30T10:00:00+00:00',
    )
    expect(parseMapData({ ...empty, generated_at: null }).generated_at).toBeNull()
    expect('generated_at' in parseMapData(empty)).toBe(false)
    expect(() => parseMapData({ ...empty, generated_at: 1 })).toThrow('unsupported map format')
  })

  it('accepts omitted aliases and validates supplied aliases as a string array', () => {
    const node = mapSample.nodes[0]!
    expect(parseMapData(mapSample).nodes[0]?.aliases).toBeUndefined()
    const withAliases = { ...mapSample, nodes: [{ ...node, aliases: ['the village'] }] }
    expect(parseMapData(withAliases).nodes[0]?.aliases).toEqual(['the village'])
    for (const aliases of ['the village', [42], null]) {
      expect(() => parseMapData({ ...mapSample, nodes: [{ ...node, aliases }] })).toThrow(
        'unsupported map format',
      )
    }
  })

  it('accepts optional source event IDs on nodes and edges and rejects non-string entries', () => {
    const source_event_ids = ['first', 'second']
    const node = { ...mapSample.nodes[0]!, source_event_ids }
    const edge = { ...mapSample.edges[0]!, source_event_ids }
    const map = { ...mapSample, nodes: [node], edges: [edge] }
    expect(parseMapData(map)).toEqual(map)
    expect(parseMapData(mapSample).nodes[0]?.source_event_ids).toBeUndefined()
    expect(parseMapData(mapSample).edges[0]?.source_event_ids).toBeUndefined()
    expect(() => parseMapData({ ...map, nodes: [{ ...node, source_event_ids: [42] }] })).toThrow(
      'unsupported map format',
    )
    expect(() => parseMapData({ ...map, edges: [{ ...edge, source_event_ids: 'first' }] })).toThrow(
      'unsupported map format',
    )
  })

  it('reports unavailable endpoints and backend validation details', async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ detail: 'Not Found' }, { status: 404 }))
    await expect(fetchMap()).rejects.toThrow('not available on this backend yet')
    fetchMock.mockResolvedValueOnce(
      Response.json({ detail: [{ msg: 'No transcript available' }] }, { status: 422 }),
    )
    await expect(generateMap()).rejects.toThrow('No transcript available')
  })

  it('reports network and non-JSON failures clearly', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await expect(fetchMap()).rejects.toThrow('Cannot reach the map backend')
    fetchMock.mockResolvedValueOnce(new Response('<html>error</html>', { status: 503 }))
    await expect(fetchMap()).rejects.toThrow('HTTP 503')
    fetchMock.mockResolvedValueOnce(new Response('invalid json'))
    await expect(fetchMap()).rejects.toThrow('unreadable map response')
  })
})

describe('map store requests', () => {
  it.each(['load', 'generate'] as const)(
    'prevents all overlapping requests during %s',
    async (action) => {
      let resolve!: (response: Response) => void
      fetchMock.mockReturnValue(
        new Promise<Response>((done) => {
          resolve = done
        }),
      )
      const store = useMapStore()
      const pending = action === 'load' ? store.loadMap() : store.generateMap()
      expect(store.loading).toBe(action === 'load')
      expect(store.generating).toBe(action === 'generate')
      await store.loadMap()
      await store.generateMap()
      expect(fetchMock).toHaveBeenCalledTimes(1)
      resolve(Response.json(mapSample))
      await pending
      expect(store.mapData).toEqual(mapSample)
      expect(store.loading || store.generating).toBe(false)
    },
  )

  it('records which action failed and resets it on the next action', async () => {
    const store = useMapStore()
    fetchMock.mockResolvedValueOnce(Response.json({ detail: 'Not Found' }, { status: 404 }))
    await store.loadMap()
    expect(store.errorSource).toBe('load')
    fetchMock.mockResolvedValueOnce(Response.json({ detail: 'Failed' }, { status: 500 }))
    await store.generateMap()
    expect(store.errorSource).toBe('generate')
    fetchMock.mockResolvedValueOnce(Response.json(mapSample))
    await store.loadMap()
    expect(store.errorSource).toBeNull()
    expect(store.error).toBeNull()
  })

  it('clears error and busy state after retrying a failed generation', async () => {
    const store = useMapStore()
    fetchMock.mockResolvedValueOnce(
      Response.json({ detail: 'Extraction unavailable' }, { status: 500 }),
    )
    await store.generateMap()
    expect(store.error).toContain('Extraction unavailable')
    expect(store.generating).toBe(false)
    expect(store.mapData).toBeNull()
    fetchMock.mockResolvedValueOnce(Response.json(mapSample))
    await store.generateMap()
    expect(store.error).toBeNull()
    expect(store.mapData).toEqual(mapSample)
  })
})

describe('map page modes', () => {
  it('shows explicitly labeled sample data without requests or store contamination', async () => {
    route.query = { demo: 'sample', location: 'Willowbrook' }
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    expect(wrapper.text()).toContain('Sample demo with fictional locations and evidence.')
    expect(wrapper.text()).toContain('Willowbrook')
    expect(wrapper.find('[aria-pressed="true"]').exists()).toBe(false)
    const location = wrapper
      .findAll('.index-list button')
      .find((button) => button.text() === 'Willowbrook')
    await location?.trigger('click')
    const details = wrapper.get('.details-panel')
    expect(details.get('h3').text()).toBe('Willowbrook')
    expect(details.findComponent(RouterLinkStub).exists()).toBe(false)
    expect(wrapper.get('.generate-button').attributes('disabled')).toBeDefined()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(useMapStore().mapData).toBeNull()
    await wrapper.get('.back-button').trigger('click')
    expect(push).toHaveBeenCalledWith({ name: 'home' })
    wrapper.unmount()
  })

  it('loads on entry, never auto-generates, and switches explicitly between API and sample', async () => {
    fetchMock.mockImplementation(async () =>
      Response.json({ nodes: [], edges: [], source_segment_count: 0 }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    expect(wrapper.text()).toContain('Loading the geographic map')
    await flushPromises()
    expect(wrapper.text()).toContain('No geographic map yet')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe('GET')
    await wrapper.get('.mode-panel button').trigger('click')
    expect(wrapper.find('[aria-label="Sample map data"]').exists()).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await wrapper.get('.mode-panel button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('No geographic map yet')
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await wrapper.get('.generate-button').trigger('click')
    await flushPromises()
    expect(fetchMock.mock.calls[2]?.[1]?.method).toBe('POST')
    wrapper.unmount()
  })

  it('explains the audio, timeline, map steps and links to the timeline when the map is empty', async () => {
    fetchMock.mockImplementation(async () =>
      Response.json({ nodes: [], edges: [], source_segment_count: 0 }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('No geographic map yet')
    expect(wrapper.findAll('.empty-steps li').map((step) => step.text())).toEqual([
      "Record or upload a session's audio.",
      'Generate the timeline on the Timeline page.',
      'Come back here and click Generate Map.',
    ])
    const link = wrapper.getComponent(RouterLinkStub)
    expect(link.text()).toBe('Go to the timeline')
    expect(link.props('to')).toEqual({ name: 'timeline' })
    wrapper.unmount()
  })

  it('shows the never-generated steps when generated_at is null', async () => {
    fetchMock.mockImplementation(async () =>
      Response.json({ nodes: [], edges: [], source_segment_count: 0, generated_at: null }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.text()).toContain('No geographic map yet')
    expect(wrapper.findAll('.empty-steps li')).toHaveLength(3)
    expect(wrapper.text()).not.toContain('No places found')
    wrapper.unmount()
  })

  it('says no places were found when a generated map has none', async () => {
    fetchMock.mockImplementation(async () =>
      Response.json({
        nodes: [],
        edges: [],
        source_segment_count: 3,
        generated_at: '2026-11-30T10:00:00+00:00',
      }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('No places found')
    expect(wrapper.text()).toContain(
      'The map was generated from 3 timeline events, but no places were found.',
    )
    expect(wrapper.text()).not.toContain('No geographic map yet')
    expect(wrapper.find('.empty-steps').exists()).toBe(false)
    const link = wrapper.getComponent(RouterLinkStub)
    expect(link.text()).toBe('Go to the timeline')
    expect(link.props('to')).toEqual({ name: 'timeline' })
    wrapper.unmount()
  })

  it('shows the never-generated steps when a generated map read no timeline events', async () => {
    fetchMock.mockImplementation(async () =>
      Response.json({
        nodes: [],
        edges: [],
        source_segment_count: 0,
        generated_at: '2026-11-30T10:00:00+00:00',
      }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.text()).toContain('No geographic map yet')
    expect(wrapper.findAll('.empty-steps li')).toHaveLength(3)
    expect(wrapper.text()).not.toContain('No places found')
    expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({ name: 'timeline' })
    wrapper.unmount()
  })

  it('switches from never generated to no places found after Generate Map', async () => {
    fetchMock
      .mockResolvedValueOnce(
        Response.json({ nodes: [], edges: [], source_segment_count: 0, generated_at: null }),
      )
      .mockResolvedValueOnce(
        Response.json({
          nodes: [],
          edges: [],
          source_segment_count: 2,
          generated_at: '2026-11-30T10:00:00+00:00',
        }),
      )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.text()).toContain('No geographic map yet')
    await wrapper.get('.generate-button').trigger('click')
    await flushPromises()
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('POST')
    expect(wrapper.text()).toContain('No places found')
    expect(wrapper.text()).toContain('2 timeline events')
    expect(wrapper.text()).not.toContain('No geographic map yet')
    wrapper.unmount()
  })

  it('replaces selected sample data with real results and resets details on mode changes', async () => {
    route.query = { demo: 'sample' }
    const realData = {
      nodes: [
        {
          id: 'real-place',
          name: 'Real session place',
          mentions: 2,
          first_seen: 3601,
          last_seen: 3661,
        },
      ],
      edges: [],
      source_segment_count: 2,
    }
    fetchMock.mockImplementation(async () => Response.json(realData))
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    const willowbrook = wrapper
      .findAll('li button')
      .find((button) => button.text() === 'Willowbrook')!
    await willowbrook.trigger('click')
    expect(wrapper.get('[aria-label="Selection details"]').text()).toContain('Willowbrook')
    await wrapper.get('.mode-panel button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Real session place')
    expect(wrapper.text()).not.toContain('Willowbrook')
    expect(wrapper.get('[aria-label="Selection details"]').text()).toContain('Select a location')
    expect(useMapStore().mapData).toEqual(realData)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await wrapper.get('.mode-panel button').trigger('click')
    expect(wrapper.text()).toContain('Willowbrook')
    expect(wrapper.text()).not.toContain('Real session place')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(useMapStore().mapData).toEqual(realData)
    wrapper.unmount()
  })

  it('explains a failed generation and retries the POST', async () => {
    fetchMock
      .mockResolvedValueOnce(
        Response.json({ nodes: [], edges: [], source_segment_count: 0, generated_at: null }),
      )
      .mockResolvedValueOnce(
        Response.json({ detail: 'Map generation failed; previous map retained' }, { status: 500 }),
      )
      .mockResolvedValueOnce(
        Response.json({
          nodes: [],
          edges: [],
          source_segment_count: 2,
          generated_at: '2026-11-30T10:00:00+00:00',
        }),
      )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    await wrapper.get('.generate-button').trigger('click')
    await flushPromises()
    const alert = wrapper.get('[role="alert"]')
    expect(alert.text()).toContain('Could not generate the map')
    expect(alert.text()).toContain('Map generation failed; previous map retained')
    expect(alert.text()).toContain(
      'If the backend is running, make sure the timeline has been generated first.',
    )
    expect(alert.text()).not.toContain('Could not retrieve the geographic map')
    expect(alert.text()).not.toContain('Retry loading')
    const retry = alert.get('button')
    expect(retry.text()).toBe('Retry generating')
    await retry.trigger('click')
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(fetchMock.mock.calls[2]?.[1]?.method).toBe('POST')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('No places found')
    wrapper.unmount()
  })

  it('shows backend errors without silently substituting the fixture', async () => {
    fetchMock.mockResolvedValue(Response.json({ detail: 'Not Found' }, { status: 404 }))
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('not available on this backend yet')
    expect(wrapper.text()).not.toContain('Willowbrook')
    expect(useMapStore().mapData).toBeNull()
    wrapper.unmount()
  })
})

describe('map location requests', () => {
  const sessionMap = {
    ...mapSample,
    nodes: mapSample.nodes.map((node) => ({
      ...node,
      aliases:
        node.name === 'Old Watchtower'
          ? ['the tower', 'the  tower', 'Silverwood Forest', 'shared']
          : ['shared'],
    })),
  }

  it('matches a complete normalized alias and prefers a canonical name over aliases', async () => {
    route.query = { location: '  THE\t TOWER ' }
    fetchMock.mockResolvedValueOnce(Response.json(sessionMap))
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    expect(wrapper.text()).toContain('Loading the geographic map')
    await flushPromises()
    expect(wrapper.get('.details-panel h3').text()).toBe('Old Watchtower')
    expect(wrapper.get('[aria-label="Unplaced locations"] [aria-pressed="true"]').text()).toBe(
      'Old Watchtower',
    )

    route.query = { location: 'Silverwood Forest' }
    await flushPromises()
    expect(wrapper.get('.details-panel h3').text()).toBe('Silverwood Forest')
    expect(fetchMock.mock.calls.map(([, options]) => options?.method)).toEqual(['GET'])
    wrapper.unmount()
  })

  it.each([
    { location: 'Watchtower', message: 'was not found on the current campaign map' },
    { location: 'shared', message: 'More than one location on the campaign map matches' },
  ])('keeps the map interactive when "$location" cannot be resolved', async ({ location, message }) => {
    route.query = { location }
    fetchMock.mockResolvedValueOnce(Response.json(sessionMap))
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    const notice = wrapper.get('.map-page > [role="status"]')
    expect(notice.text()).toContain(message)
    expect(notice.text()).toContain(location)
    expect(wrapper.find('[aria-pressed="true"]').exists()).toBe(false)

    await wrapper.get('[aria-label="Unplaced locations"] button').trigger('click')
    expect(wrapper.get('.details-panel h3').text()).toBe('Old Watchtower')
    expect(fetchMock.mock.calls.map(([, options]) => options?.method)).toEqual(['GET'])
    wrapper.unmount()
  })

  it('reports equally named canonical nodes as ambiguous', async () => {
    route.query = { location: 'Old Watchtower' }
    fetchMock.mockResolvedValueOnce(
      Response.json({
        ...sessionMap,
        nodes: [
          ...sessionMap.nodes,
          { id: 'other-tower', name: 'OLD WATCHTOWER', mentions: 1, first_seen: 0, last_seen: 0 },
        ],
      }),
    )
    const wrapper = mount(MapView, { global: { stubs: { RouterLink: RouterLinkStub } } })
    await flushPromises()
    expect(wrapper.get('.map-page > [role="status"]').text()).toContain(
      'More than one location on the campaign map matches',
    )
    expect(wrapper.find('[aria-pressed="true"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
