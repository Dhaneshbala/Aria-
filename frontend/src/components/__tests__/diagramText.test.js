import { describe, it, expect } from 'vitest'
import { stripDiagramJson } from '../diagramText'

describe('stripDiagramJson', () => {
  it('hides a raw nested mind-map spec', () => {
    const spec = JSON.stringify({
      center: 'Water Cycle',
      branches: [
        { label: 'Evaporation', children: [{ label: 'Sun heats water' }] },
      ],
    })
    expect(stripDiagramJson(spec)).toBe('')
  })

  it('hides a flat visual_type/node spec', () => {
    const spec = JSON.stringify({
      visual_type: 'mindmap',
      title: 'Volcanoes',
      nodes: [{ id: 'n1', label: 'Magma' }],
      edges: [],
    })
    expect(stripDiagramJson(spec)).toBe('')
  })

  it('hides a partially streamed spec', () => {
    expect(stripDiagramJson('{ "center": "Water Cycle", "branches": [')).toBe('')
  })

  it('keeps prose that surrounds a spec', () => {
    const text = 'Water keeps moving.\n\n{"visual_type":"mindmap","nodes":[{"label":"Rain"}]}\n\nIt repeats.'
    expect(stripDiagramJson(text)).toBe('Water keeps moving.\n\nIt repeats.')
  })

  it('keeps prose before a partial spec', () => {
    const text = 'Water keeps moving.\n\n{"center":"Water Cycle","branches":['
    expect(stripDiagramJson(text)).toBe('Water keeps moving.')
  })

  it('hides a fenced diagram spec', () => {
    const text = '```json\n{"nodes":[{"label":"Rain"}],"edges":[]}\n```'
    expect(stripDiagramJson(text)).toBe('')
  })

  it('leaves ordinary prose and non-diagram JSON alone', () => {
    expect(stripDiagramJson('Water evaporates and condenses.')).toBe('Water evaporates and condenses.')
    expect(stripDiagramJson('{"answer":42}')).toBe('{"answer":42}')
  })
})
