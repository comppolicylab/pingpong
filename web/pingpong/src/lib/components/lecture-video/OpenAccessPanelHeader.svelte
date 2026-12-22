<script lang="ts">
	import { CloseOutline } from 'flowbite-svelte-icons';

	let {
		panel,
		chatAvailable,
		position = $bindable(),
		draggable,
		onselect,
		ondrag,
		ondragend
	}: {
		panel: 'checks' | 'chat' | null;
		chatAvailable: boolean;
		position: 'closed' | 'split' | 'expanded';
		draggable: boolean;
		onselect: (panel: 'checks' | 'chat') => void;
		ondrag: (deltaY: number) => void;
		ondragend: (velocityY: number) => void;
	} = $props();

	const DRAG_THRESHOLD_PX = 6;

	let pointerId: number | null = null;
	let startY = 0;
	let dragging = false;
	let suppressClick = false;
	let samples: { y: number; time: number }[] = [];

	function startDrag(event: PointerEvent) {
		if (!draggable || !event.isPrimary || event.button !== 0) return;
		pointerId = event.pointerId;
		startY = event.clientY;
		dragging = false;
		suppressClick = false;
		samples = [{ y: event.clientY, time: event.timeStamp }];
	}

	function moveDrag(event: PointerEvent) {
		if (event.pointerId !== pointerId) return;
		if (!dragging) {
			if (Math.abs(event.clientY - startY) < DRAG_THRESHOLD_PX) return;
			dragging = true;
			suppressClick = true;
			startY = event.clientY;
			(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
		}
		samples = [
			...samples.filter((sample) => event.timeStamp - sample.time < 100),
			{ y: event.clientY, time: event.timeStamp }
		];
		ondrag(event.clientY - startY);
	}

	function finishDrag(event: PointerEvent) {
		if (event.pointerId !== pointerId) return;
		pointerId = null;
		if (!dragging) return;
		dragging = false;
		const recent = samples.filter((sample) => event.timeStamp - sample.time < 100);
		const elapsed = recent.length ? event.timeStamp - recent[0].time : 0;
		ondragend(elapsed > 0 ? (event.clientY - recent[0].y) / elapsed : 0);
	}
</script>

<!-- svelte-ignore a11y_no_static_element_interactions (The handle button is the keyboard equivalent.) -->
<div
	class="shrink-0 border-b border-slate-200 bg-white select-none {draggable ? 'touch-none' : ''}"
	onpointerdown={startDrag}
	onpointermove={moveDrag}
	onpointerup={finishDrag}
	onpointercancel={finishDrag}
	onclickcapture={(event) => {
		if (!suppressClick || event.detail === 0) return;
		suppressClick = false;
		event.stopPropagation();
		event.preventDefault();
	}}
>
	{#if draggable}
		<button
			type="button"
			class="flex h-5 w-full cursor-grab items-center justify-center"
			aria-label={position === 'expanded' ? 'Show slide' : 'Expand panel'}
			aria-expanded={position === 'expanded'}
			onclick={() => (position = position === 'expanded' ? 'split' : 'expanded')}
		>
			<span class="h-1 w-9 rounded-full bg-slate-300"></span>
		</button>
	{/if}
	<div class="flex min-h-12 items-center gap-2 pr-[calc(0.25rem+var(--oa-inset-right,0px))] pl-3.5">
		<h2
			class="min-w-0 flex-1 truncate font-bold text-slate-900 {draggable
				? 'text-lg max-[380px]:text-base'
				: 'text-base'}"
		>
			{panel !== 'chat'
				? 'Learning Checks'
				: draggable
					? 'Ask about this lesson'
					: 'Ask a question'}
		</h2>
		{#if chatAvailable}
			<button
				type="button"
				class="min-h-9 shrink-0 rounded-full bg-slate-100 px-3 text-xs font-medium text-slate-700"
				aria-label={panel === 'chat' ? 'Learning Checks' : 'Chat'}
				onclick={() => onselect(panel === 'chat' ? 'checks' : 'chat')}
			>
				{panel !== 'chat' ? 'Chat' : draggable ? 'Learning Checks' : 'Checks'}
			</button>
		{/if}
		<button
			type="button"
			class="grid size-11 shrink-0 place-items-center text-slate-900"
			aria-label="Close panel"
			onclick={() => (position = 'closed')}
		>
			<CloseOutline class="size-6" />
		</button>
	</div>
</div>
