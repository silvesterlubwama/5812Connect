/**
 * The commercial invoice for a shipment: value the used lines at the lowest this
 * kind of item has gone out at before, build the invoice from what is packed,
 * fix any line by hand, then print it. Paperwork only — nothing posts to the books.
 */
import React, { useState } from 'react';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '../ui/dialog';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { toast } from 'sonner';
import api from '../../services/api';
import { blobErrorMessage } from '../../utils/blobError';

const money = n => `$${Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export function ShipmentInvoiceDialog({ shipmentId, shipmentName, open, onOpenChange }) {
  const [invoice, setInvoice] = useState(null);
  const [valuation, setValuation] = useState(null);
  const [busy, setBusy] = useState('');

  const call = async (what, fn) => {
    setBusy(what);
    try { return await fn(); } finally { setBusy(''); }
  };

  const runValuation = (apply) => call(apply ? 'apply' : 'value', async () => {
    try {
      const r = await api.post(`/shipments/${shipmentId}/value-used?apply=${apply}`);
      setValuation(r.data);
      if (apply) {
        toast.success(`${r.data.changed.length} line${r.data.changed.length === 1 ? '' : 's'} re-valued`);
        if (invoice) await build();
      } else if (!r.data.changed.length) {
        toast.success('Every used line is already at its lowest recorded price');
      }
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not value the items'); }
  });

  const build = () => call('build', async () => {
    try {
      const r = await api.post(`/shipments/${shipmentId}/invoice`);
      setInvoice(r.data);
      toast.success(`Invoice ${r.data.number} built from what is packed`);
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not build the invoice'); }
  });

  const load = () => call('load', async () => {
    try {
      const r = await api.get(`/shipments/${shipmentId}/invoice`);
      setInvoice(r.data);
    } catch { /* none built yet — the build button is right there */ }
  });

  const save = () => call('save', async () => {
    try {
      const r = await api.put(`/shipments/${shipmentId}/invoice`, { lines: invoice.lines });
      setInvoice(r.data);
      toast.success('Invoice saved');
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not save the invoice'); }
  });

  const print = () => call('print', async () => {
    try {
      const r = await api.get(`/shipments/${shipmentId}/invoice.pdf`, { responseType: 'blob' });
      const url = URL.createObjectURL(new Blob([r.data], { type: 'application/pdf' }));
      const a = document.createElement('a');
      a.href = url;
      a.download = `${invoice?.number || 'invoice'}.pdf`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
    } catch (e) { toast.error(await blobErrorMessage(e, 'PDF generation failed')); }
  });

  const setLine = (i, patch) => setInvoice(inv => {
    const lines = inv.lines.map((ln, j) => j === i ? { ...ln, ...patch } : ln);
    const line = lines[i];
    line.line_total_usd = Number(line.unit_value_usd || 0) * Number(line.qty || 0);
    return { ...inv, lines, total_usd: lines.reduce((s, l) => s + Number(l.line_total_usd || 0), 0) };
  });

  return (
    <Dialog open={open} onOpenChange={(v) => { onOpenChange(v); if (v) load(); }}>
      <DialogContent className="max-w-4xl max-h-[88vh] overflow-y-auto" data-testid="shipment-invoice-dialog">
        <DialogHeader>
          <DialogTitle>Commercial invoice — {shipmentName}</DialogTitle>
          <DialogDescription>
            Used goods are valued at the lowest price the same item has been declared at before.
            Customs paperwork only; nothing is posted to the books.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!!busy}
            onClick={() => runValuation(false)} data-testid="invoice-run-valuation">
            {busy === 'value' ? 'Checking…' : 'Run valuation (check only)'}
          </Button>
          <Button size="sm" className="h-8 text-xs" disabled={!!busy}
            onClick={build} data-testid="invoice-build">
            {busy === 'build' ? 'Building…' : 'Build from what is packed'}
          </Button>
          {invoice && (
            <>
              <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!!busy}
                onClick={save} data-testid="invoice-save">{busy === 'save' ? 'Saving…' : 'Save edits'}</Button>
              <Button size="sm" variant="outline" className="h-8 text-xs" disabled={!!busy}
                onClick={print} data-testid="invoice-print">Print</Button>
            </>
          )}
        </div>

        {valuation && (
          <div className="rounded-lg border p-3 text-xs space-y-1" data-testid="invoice-valuation-report">
            <p className="font-semibold">
              {valuation.applied ? 'Re-valued' : 'Would re-value'} {valuation.changed.length} line
              {valuation.changed.length === 1 ? '' : 's'} · {valuation.left_alone} already lowest ·
              total {money(valuation.total_after)}
            </p>
            <ul className="text-muted-foreground space-y-0.5 max-h-32 overflow-y-auto">
              {valuation.changed.slice(0, 20).map(c => (
                <li key={c.item_id}>· {c.description || c.name}: {money(c.was)} → {money(c.now)} (from {c.based_on})</li>
              ))}
            </ul>
            {valuation.no_previous_price?.length > 0 && (
              <p className="text-amber-700">
                No previous price for {valuation.no_previous_price.length} item
                {valuation.no_previous_price.length === 1 ? '' : 's'} — set those by hand below.
              </p>
            )}
            {!valuation.applied && valuation.changed.length > 0 && (
              <Button size="sm" className="h-7 text-xs mt-1" disabled={!!busy}
                onClick={() => runValuation(true)} data-testid="invoice-apply-valuation">
                {busy === 'apply' ? 'Applying…' : 'Apply these values'}
              </Button>
            )}
          </div>
        )}

        {invoice && (
          <div className="space-y-2" data-testid="invoice-lines">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold">{invoice.number} · {invoice.lines.length} lines</span>
              <span className="font-semibold" data-testid="invoice-total">{money(invoice.total_usd)}</span>
            </div>
            <div className="max-h-[42vh] overflow-y-auto divide-y border rounded-lg">
              {invoice.lines.map((ln, i) => (
                <div key={ln.id} className="flex items-center gap-2 p-2 text-xs" data-testid={`invoice-line-${i}`}>
                  <span className="w-6 text-muted-foreground">{i + 1}</span>
                  <Input className="h-7 text-xs flex-1" value={ln.description}
                    onChange={e => setLine(i, { description: e.target.value })}
                    data-testid={`invoice-desc-${i}`} />
                  <Input className="h-7 text-xs w-16 text-right" type="number" min="0" value={ln.qty}
                    onChange={e => setLine(i, { qty: parseInt(e.target.value) || 0 })}
                    data-testid={`invoice-qty-${i}`} />
                  <Input className="h-7 text-xs w-24 text-right" type="number" min="0" step="0.01"
                    value={ln.unit_value_usd}
                    onChange={e => setLine(i, { unit_value_usd: parseFloat(e.target.value) || 0 })}
                    data-testid={`invoice-unit-${i}`} />
                  <span className="w-24 text-right tabular-nums">{money(ln.line_total_usd)}</span>
                </div>
              ))}
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

export default ShipmentInvoiceDialog;
