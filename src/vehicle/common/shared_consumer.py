"""Independent CPU consumer. Durable state/decisions precede every XACK."""
from .shared_transport import GROUPS, acknowledge, decode_event, check_server, ensure_groups
from .runtime_metrics import RuntimeMetrics


class SharedConsumer:
    def __init__(self, settings, service, name, state, deliver, *, client=None,
                 batch_size=32, block_ms=250, reclaim_ms=60000, hook=lambda phase:None):
        if service not in ('plate','attributes') or not 1 <= batch_size <= 128 or not 1 <= block_ms <= 1000 or reclaim_ms < 1:
            raise ValueError('bounded_consumer_configuration')
        self.settings, self.service, self.name = settings, service, name
        self.group = GROUPS[0 if service == 'plate' else 1]
        self.state, self.deliver, self.hook = state, deliver, hook
        self.client = client or settings.client()
        self.batch_size, self.block_ms, self.reclaim_ms = batch_size, block_ms, reclaim_ms
        self.cursor = '0-0'
        self.batches = self.events = 0
        self.last_entry_id = self.last_event_id = None
        self.metrics = RuntimeMetrics()
        check_server(self.client)
        ensure_groups(self.client, settings.stream)

    def read(self):
        # Retry this process's own unacknowledged inputs first, then reclaim
        # abandoned work. Never steal an active consumer's fresh pending work.
        rows = self.client.xreadgroup(self.group, self.name,
            {self.settings.stream:'0'}, count=self.batch_size)
        if rows and rows[0][1]: return rows[0][1]
        claimed = self.client.xautoclaim(self.settings.stream,self.group,self.name,
            self.reclaim_ms,start_id=self.cursor,count=self.batch_size)
        self.cursor = claimed[0]
        if claimed[1]: return claimed[1]
        rows = self.client.xreadgroup(self.group,self.name,{self.settings.stream:'>'},
            count=self.batch_size,block=self.block_ms)
        return rows[0][1] if rows else []

    def step(self):
        with self.metrics.span('redis.read_wait'): rows = self.read()
        if not rows: return 0
        events = []
        with self.metrics.span('postgres.state_transaction'), self.state.transaction():
            for entry_id, fields in rows:
                self.last_entry_id,self.last_event_id = entry_id,None
                if set(fields) != {b'json'}: raise ValueError('inference_stream_fields')
                event = decode_event(fields[b'json'], self.settings)
                self.last_event_id = event['event_id']
                with self.metrics.span('cpu.aggregate_and_persist'):
                    self.state.apply(self.service, event, fields[b'json'])
                events.append((entry_id,event))
            self.hook('before_state_commit')
        self.hook('state_committed')
        for entry_id,event in events:
            self.last_entry_id,self.last_event_id=entry_id,event['event_id']
            with self.metrics.span('postgres.delivery'): self.deliver(event)
            self.hook('committed_before_ack')
            with self.metrics.span('redis.ack'): acknowledge(self.client,self.settings,self.group,entry_id)
            self.events += 1
            self.hook('acknowledged')
        self.batches += 1
        return len(events)

    def close(self):
        self.client.close()
