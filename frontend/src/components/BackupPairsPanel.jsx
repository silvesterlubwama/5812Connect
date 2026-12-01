/**
 * Pair this deployment with another so each holds the other's nightly copy.
 *
 * Nothing runs in step: the partner simply keeps full archives. If this box
 * dies, an administrator restores the newest copy over there and the network
 * administrator points traffic at it.
 */
import React, { useEffect, useState } from 'react';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from './ui/card';
import { Button } from './ui/button';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Badge } from './ui/badge';
import { Link2, Send, Trash2, Copy, ShieldCheck } from 'lucide-react';
import api from '../services/api';
import { toast } from 'sonner';
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from './ui/alert-dialog';

export default function BackupPairsPanel() {
  const [pairs, setPairs] = useState([]);
  const [held, setHeld] = useState([]);
  const [form, setForm] = useState({ partner_url: '', label: '', token: '' });
  const [issued, setIssued] = useState(null);
  const [confirming, setConfirming] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    const [p, s] = await Promise.all([
      api.get('/admin/backup-pairs').catch(() => ({ data: [] })),
      api.get('/admin/backup-pairs/snapshots').catch(() => ({ data: [] })),
    ]);
    setPairs(p.data || []);
    setHeld(s.data || []);
  };
  useEffect(() => { load(); }, []);

  const pair = async () => {
    if (!form.partner_url) { toast.error("Enter the partner's address"); return; }
    setBusy(true);
    try {
      const r = await api.post('/admin/backup-pairs', form);
      setIssued(r.data);
      setForm({ partner_url: '', label: '', token: '' });
      toast.success('Paired — copy the token onto the other deployment');
      await load();
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not pair'); }
    finally { setBusy(false); }
  };

  const pushNow = async (id) => {
    try {
      const r = await api.post(`/admin/backup-pairs/${id}/push-now`);
      toast.success(r.data?.message || 'Sending a copy now');
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not start the copy'); }
  };

  const unpair = async () => {
    const pair = confirming;
    setConfirming(null);
    try {
      await api.delete(`/admin/backup-pairs/${pair.id}`);
      if (issued?.id === pair.id) setIssued(null);
      toast.success('Unpaired');
      await load();
    } catch (e) { toast.error(e?.response?.data?.detail || 'Could not unpair'); }
  };

  return (
    <Card data-testid="backup-pairs-panel">
      <CardHeader className="pb-3">
        <CardTitle className="text-base flex items-center gap-2"><Link2 size={16} /> Paired deployments</CardTitle>
        <CardDescription className="text-xs">
          Two deployments keeping each other's backups — they don't have to be the same kind of server.
          A full copy (records and uploaded files) travels each night at 2:30am. If one goes down, restore
          the newest copy on the other and reroute traffic.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid sm:grid-cols-3 gap-2">
          <div className="space-y-1">
            <Label className="text-xs">Partner address</Label>
            <Input className="h-8 text-xs" placeholder="https://standby.example.org" value={form.partner_url}
              onChange={e => setForm({ ...form, partner_url: e.target.value })} data-testid="pair-url-input" />
          </div>
          <div className="space-y-1">
            <Label className="text-xs">Name it</Label>
            <Input className="h-8 text-xs" placeholder="Office appliance" value={form.label}
              onChange={e => setForm({ ...form, label: e.target.value })} data-testid="pair-label-input" />
          </div>
          <div className="space-y-1">
            <Label className="text-xs">Token from the other side</Label>
            <Input className="h-8 text-xs" placeholder="leave blank on the first side" value={form.token}
              onChange={e => setForm({ ...form, token: e.target.value })} data-testid="pair-token-input" />
          </div>
        </div>
        <Button size="sm" onClick={pair} disabled={busy} data-testid="pair-create-btn">
          {busy ? 'Pairing…' : 'Pair these deployments'}
        </Button>

        {issued?.token && (
          <div className="rounded-lg border border-emerald-300 bg-emerald-50 p-3" data-testid="pair-token-issued">
            <p className="text-xs font-semibold text-emerald-900 flex items-center gap-1">
              <ShieldCheck size={13} /> Shown once — paste this on {issued.label}
            </p>
            <code className="block mt-1 text-[11px] break-all bg-white/70 rounded px-2 py-1">{issued.token}</code>
            <Button size="sm" variant="ghost" className="h-7 text-[11px] mt-1"
              onClick={() => { navigator.clipboard.writeText(issued.token); toast.success('Copied'); }}
              data-testid="pair-token-copy">
              <Copy size={11} className="mr-1" /> Copy token
            </Button>
          </div>
        )}

        <div className="space-y-2">
          {pairs.length === 0 && <p className="text-xs text-muted-foreground">Not paired with anything yet.</p>}
          {pairs.map(p => (
            <div key={p.id} className="flex items-center justify-between gap-2 rounded-lg border p-2.5" data-testid={`pair-row-${p.id}`}>
              <div className="min-w-0">
                <p className="text-xs font-medium truncate">{p.label}</p>
                <p className="text-[10px] text-muted-foreground truncate">{p.partner_url}</p>
                <p className="text-[10px] mt-0.5">
                  {p.last_push_error
                    ? <span className="text-destructive">Last copy failed: {p.last_push_error}</span>
                    : p.last_push_at
                      ? <span className="text-emerald-700">Last sent {String(p.last_push_at).slice(0, 16).replace('T', ' ')} · {Math.round((p.last_push_bytes || 0) / 1048576)} MB</span>
                      : <span className="text-muted-foreground">Nothing sent yet</span>}
                  {p.last_receive_at && <span className="text-muted-foreground"> · last received {String(p.last_receive_at).slice(0, 16).replace('T', ' ')}</span>}
                </p>
              </div>
              <div className="flex gap-1 shrink-0">
                <Button size="sm" variant="outline" className="h-7 text-[11px]" onClick={() => pushNow(p.id)} data-testid={`pair-push-${p.id}`}>
                  <Send size={11} className="mr-1" /> Send a copy now
                </Button>
                <Button size="sm" variant="ghost" className="h-7 text-[11px] text-destructive" onClick={() => setConfirming(p)} data-testid={`pair-remove-${p.id}`}>
                  <Trash2 size={11} />
                </Button>
              </div>
            </div>
          ))}
        </div>

        {held.length > 0 && (
          <div>
            <p className="text-xs font-semibold mb-1">Copies this server is holding for others</p>
            <div className="space-y-1">
              {held.slice(0, 8).map(s => (
                <div key={s.id} className="flex items-center justify-between text-[11px] border rounded px-2 py-1" data-testid={`pair-snapshot-${s.id}`}>
                  <span className="truncate">{s.label} · {String(s.received_at).slice(0, 16).replace('T', ' ')}</span>
                  <span className="flex items-center gap-2 shrink-0">
                    {s.megabytes} MB
                    <Badge variant={s.on_disk ? 'outline' : 'destructive'} className="text-[9px]">
                      {s.on_disk ? 'on disk' : 'missing'}
                    </Badge>
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}
      </CardContent>
      <AlertDialog open={!!confirming} onOpenChange={o => { if (!o) setConfirming(null); }}>
        <AlertDialogContent data-testid="pair-remove-confirm">
          <AlertDialogHeader>
            <AlertDialogTitle>Stop backing up to {confirming?.label}?</AlertDialogTitle>
            <AlertDialogDescription>
              Nothing more will be sent there. Copies already held on that server stay where they are.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel data-testid="pair-remove-cancel">Keep it</AlertDialogCancel>
            <AlertDialogAction onClick={unpair} data-testid="pair-remove-confirm-btn">Unpair</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}
