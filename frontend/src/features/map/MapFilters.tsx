import { shorten } from '../runs/Question'
import type { MapChat, MapFilter } from './filter'

const PERIODS = [
  { days: 7, label: 'last 7 days' },
  { days: 30, label: 'last 30 days' },
]

interface Props {
  chats: MapChat[]
  filter: MapFilter
  onFilter: (filter: MapFilter) => void
}

/** Which chats and which time the map and its overview cover. */
export function MapFilters({ chats, filter, onFilter }: Props) {
  const only = filter.chats.length === 1 && chats.find((c) => c.id === filter.chats[0])
  const which = only ? shorten(only.title, 60) : filter.chats.length ? `${filter.chats.length} chats` : 'All your chats'
  const period = PERIODS.find((p) => p.days === filter.days)
  const toggle = (id: string, on: boolean) => onFilter({ ...filter, chats: on ? [...filter.chats, id] : filter.chats.filter((c) => c !== id) })
  return (
    <div className="map-filters">
      <button type="button" className="btn" popoverTarget="map-filter">
        <span>{which}{period && `, ${period.label}`}</span><i className="caret" aria-hidden="true" />
      </button>
      {(filter.chats.length > 0 || filter.days) && (
        <button type="button" className="btn ghost" onClick={() => onFilter({ chats: [], days: null })}>Clear filter</button>
      )}
      <div id="map-filter" popover="auto" className="map-filter" role="dialog" aria-label="Filter the map">
        <label className="field">
          <span>Answered</span>
          <select className="input" value={filter.days ?? ''} onChange={(e) => onFilter({ ...filter, days: Number(e.target.value) || null })}>
            <option value="">At any time</option>
            {PERIODS.map((p) => <option key={p.days} value={p.days}>In the {p.label}</option>)}
          </select>
        </label>
        <fieldset>
          <legend>Chats</legend>
          {chats.map((c) => (
            <label key={c.id} className="check">
              <input type="checkbox" checked={filter.chats.includes(c.id)} onChange={(e) => toggle(c.id, e.target.checked)} />
              <span>{shorten(c.title, 90)} <span className="muted">({c.count})</span></span>
            </label>
          ))}
        </fieldset>
      </div>
    </div>
  )
}
