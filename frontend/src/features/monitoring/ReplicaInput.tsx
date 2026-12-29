import { useRef } from 'react';
import { Minus, Plus } from 'lucide-react';

import { BumbleCDActionIcon, BumbleCDNumberInput } from '@/ui';

export function ReplicaInput({ name, label, description, value, min, max, disabled, onChange }: {
  name?: string; min: number;
  label: string; description: string; value: number | string; max: number; disabled: boolean;
  onChange: (value: number | string) => void;
}) {
  const handlers = useRef<BumbleCDNumberInput.Handlers>(undefined);
  return (
    <BumbleCDNumberInput name={name} label={label} description={description} placeholder="1" required
      handlersRef={handlers} min={min} max={max} hideControls allowDecimal={false} disabled={disabled}
      value={value ?? ''} onChange={onChange}
      leftSectionPointerEvents="all" rightSectionPointerEvents="all"
      leftSection={
        <BumbleCDActionIcon type="button" aria-label={'Decrease ' + label} variant="default" size="sm"
          disabled={disabled || Number(value) <= min} onClick={() => handlers.current?.decrement()}>
          <Minus size={14} />
        </BumbleCDActionIcon>
      }
      rightSection={
        <BumbleCDActionIcon type="button" aria-label={'Increase ' + label} variant="default" size="sm"
          disabled={disabled || Number(value) >= max} onClick={() => handlers.current?.increment()}>
          <Plus size={14} />
        </BumbleCDActionIcon>
      } />
  );
}
