/**
 * The counter scale, where the cashier can see it: connect once, then every
 * weighed line can take the reading instead of being typed.
 */
import React, { useEffect, useState } from 'react';
import { Scale } from 'lucide-react';
import { Button } from '../ui/button';
import {
  Popover, PopoverContent, PopoverTrigger,
} from '../ui/popover';
import { toast } from 'sonner';
import {
  connectSerialScale, connectBluetoothScale, disconnectScale,
  getScaleConfig, isScaleConnected, onWeight, scaleCapabilities, currentWeight,
} from '../../utils/tillScale';

export function TillScaleButton() {
  const [reading, setReading] = useState(currentWeight());
  const [connected, setConnected] = useState(isScaleConnected());
  const [busy, setBusy] = useState(false);
  const caps = scaleCapabilities();
  const cfg = getScaleConfig();

  useEffect(() => onWeight(w => { setReading(w); setConnected(isScaleConnected()); }), []);

  const connect = async (how) => {
    setBusy(true);
    try {
      const r = how === 'serial' ? await connectSerialScale() : await connectBluetoothScale();
      if (r.ok) { toast.success(`${r.name} connected`); setConnected(true); }
      else toast.error(r.reason);
    } finally { setBusy(false); }
  };

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm"
          className={`h-8 text-xs gap-1 ${connected ? 'border-green-300 text-green-700' : ''}`}
          data-testid="till-scale-btn" title="Counter scale">
          <span className={`w-1.5 h-1.5 rounded-full ${connected ? 'bg-green-500' : 'bg-muted-foreground'}`} />
          <Scale size={12} />
          {connected ? `${reading.kg.toFixed(3)} kg` : 'Scale'}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 text-xs space-y-2" data-testid="till-scale-panel">
        <p className="font-semibold text-sm">Counter scale</p>
        {connected ? (
          <>
            <div className="rounded border p-2 text-center" data-testid="till-scale-reading">
              <p className="text-2xl font-bold tabular-nums">{reading.kg.toFixed(3)} <span className="text-sm">kg</span></p>
              <p className={reading.stable ? 'text-emerald-700' : 'text-amber-700'}>
                {reading.stable ? 'Steady' : 'Settling…'}
              </p>
            </div>
            <p className="text-muted-foreground">
              On a weighed item, tap <strong>Scale</strong> on its line and the reading goes in.
            </p>
            <Button variant="ghost" size="sm" className="h-7 text-xs w-full text-destructive"
              data-testid="till-scale-disconnect"
              onClick={async () => { await disconnectScale(); setConnected(false); toast.success('Scale released'); }}>
              Release the scale
            </Button>
          </>
        ) : (
          <>
            <p className="text-muted-foreground">
              Connect the scale once per shift and weighed items stop being typed in.
            </p>
            <Button size="sm" className="h-8 text-xs w-full" disabled={busy || !caps.serial}
              onClick={() => connect('serial')} data-testid="till-scale-connect-serial">
              Cabled scale (USB or serial)
            </Button>
            <Button size="sm" variant="outline" className="h-8 text-xs w-full" disabled={busy || !caps.bluetooth}
              onClick={() => connect('bluetooth')} data-testid="till-scale-connect-bt">
              Bluetooth scale
            </Button>
            {!caps.serial && !caps.bluetooth && (
              <p className="text-amber-700" data-testid="till-scale-unsupported">
                This device cannot read a scale — use Chrome on a computer, or keep typing weights in.
              </p>
            )}
            {cfg.connection !== 'none' && (
              <p className="text-muted-foreground">Last used: {cfg.connection === 'serial' ? 'cabled scale' : cfg.scaleName || 'Bluetooth scale'}</p>
            )}
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}

export default TillScaleButton;
