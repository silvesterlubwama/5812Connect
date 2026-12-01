/**
 * The week's price changes — what the tills set, what came off the scale, and
 * what someone edited in the catalogue. Managers only.
 */
import React, { useEffect, useState } from 'react';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog';
import { Badge } from './ui/badge';
import { Button } from './ui/button';
import { Input } from './ui/input';
import api from '../services/api';
import { toast } from 'sonner';

const KIND_LABEL = {
  till_price: 'Set at the till',
  weighed: 'Weighed',
  catalogue: 'Catalogue edit',
};

export function PriceChangeLogDialog({ open, onOpenChange, locationId }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const today = new Date().toISOString().slice(0, 10);
  const weekAgo = new Date(Date.now() - 6 * 864e5).toISOString().slice(0, 10);
  const [range, setRange] = useState({ start: weekAgo, end: today });

  const load = async () => {
    setLoading(true);
    try {
      const r = await api.get('/price-changes', {
        params: { start: range.start, end: range.end, location_id: locationId || undefined },
      });
      setData(r.data);
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not load the price log');
    } finally { setLoading(false); }
  };

  useEffect(() => { if (open) load(); /* eslint-disable-next-line */ }, [open]);

  const money = n => Number(n || 0).toLocaleString();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto" data-testid="price-log-dialog">
        <DialogHeader>
          <DialogTitle>Price changes</DialogTitle>
          <DialogDescription>
            Every price that moved — by whom, at which shop, and by how much.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-end gap-2">
          <div>
            <p className="text-[11px] text-muted-foreground mb-1">From</p>
            <Input type="date" className="h-8 text-xs" value={range.start}
              onChange={e => setRange({ ...range, start: e.target.value })} data-testid="price-log-start" />
          </div>
          <div>
            <p className="text-[11px] text-muted-foreground mb-1">To</p>
            <Input type="date" className="h-8 text-xs" value={range.end}
              onChange={e => setRange({ ...range, end: e.target.value })} data-testid="price-log-end" />
          </div>
          <Button size="sm" variant="outline" className="h-8 text-xs" onClick={load} disabled={loading}
            data-testid="price-log-refresh">{loading ? 'Loading…' : 'Show'}</Button>
        </div>

        {data && (
          <>
            {data.by_person?.length > 0 && (
              <div className="rounded-lg border divide-y" data-testid="price-log-by-person">
                {data.by_person.map(p => (
                  <div key={p.person} className="flex items-center justify-between px-3 py-2 text-xs">
                    <span className="font-medium">{p.person}</span>
                    <span className="flex items-center gap-3">
                      <span className="text-muted-foreground">
                        {p.changes} change{p.changes === 1 ? '' : 's'}
                        {p.catalogue_edits > 0 && ` (${p.catalogue_edits} catalogue)`}
                      </span>
                      {p.given_away > 0 && <span className="text-emerald-700">−{money(p.given_away)} given</span>}
                      {p.added > 0 && <span className="text-amber-700">+{money(p.added)} added</span>}
                    </span>
                  </div>
                ))}
              </div>
            )}

            <div className="space-y-1.5">
              {data.changes.length === 0 && (
                <p className="text-xs text-muted-foreground py-6 text-center" data-testid="price-log-empty">
                  No prices changed in that stretch.
                </p>
              )}
              {data.changes.map(c => (
                <div key={c.id} className="flex items-start justify-between gap-2 rounded border p-2 text-xs"
                     data-testid={`price-log-row-${c.id}`}>
                  <div className="min-w-0">
                    <p className="font-medium truncate">{c.product_name || c.product_id}</p>
                    <p className="text-[10px] text-muted-foreground">
                      {String(c.created_at).slice(0, 16).replace('T', ' ')} · {c.changed_by_name}
                      {c.sale_id ? ` · ${c.sale_id}` : ''}
                      {c.qty && c.unit ? ` · ${c.qty} ${c.unit}` : ''}
                    </p>
                  </div>
                  <div className="text-right shrink-0">
                    <Badge variant="outline" className="text-[9px] mb-1">{KIND_LABEL[c.kind] || c.kind}</Badge>
                    {c.kind === 'weighed' ? (
                      <p className="text-[11px]">{money(c.new_price)} per {c.unit || 'unit'}</p>
                    ) : (
                      <p className={`text-[11px] font-semibold ${c.change_pct < 0 ? 'text-emerald-700' : 'text-amber-700'}`}>
                        {money(c.old_price)} → {money(c.new_price)}
                        {c.change_pct ? ` (${c.change_pct > 0 ? '+' : ''}${c.change_pct}%)` : ''}
                      </p>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

export default PriceChangeLogDialog;
