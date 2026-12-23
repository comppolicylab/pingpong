<script lang="ts">
	import ThreadHeader from '#lib/components/ThreadHeader.svelte';
	import { page } from '#lib/stores/page.ts';
	import { onMount, setContext } from 'svelte';
	import { writable } from 'svelte/store';
	import { headerState } from '#lib/stores/header.ts';

	export let data;

	let headerEl: HTMLDivElement;
	const headerHeightStore = writable(0);

	// Register the LTI header component when this layout mounts
	$: isNewHeaderLayout = data.forceCollapsedLayout && data.forceShowSidebarButton;

	// Update props reactively when data changes
	$: if (isNewHeaderLayout) {
		headerState.set({
			kind: 'thread',
			props: {
				current: data.class,
				classes: data.classes,
				canManage: data.canManage,
				isOnClassPage,
				isSharedPage: data.isSharedAssistantPage || data.isSharedThreadPage,
				isNewHeaderLayout: true
			}
		});
	}

	onMount(() => {
		headerHeightStore.set(headerEl?.offsetHeight ?? 0);
	});

	setContext('headerHeightStore', headerHeightStore);

	// Figure out if we're on the assistant page.
	// When we are, we want to show the "Manage Class" link.
	// For every other page, we show the "View Class Page" link.
	$: isOnClassPage = $page.url.pathname === `/group/${data.class?.id}/assistant`;
</script>

<div class="relative flex h-full w-full flex-col">
	{#if !(data.isSharedAssistantPage || data.isSharedThreadPage) && !isNewHeaderLayout}
		<div bind:this={headerEl} class="print-hidden sticky top-0 z-20 bg-white">
			<ThreadHeader
				current={data.class}
				classes={data.classes}
				canManage={data.canManage}
				{isOnClassPage}
				isSharedPage={data.isSharedAssistantPage || data.isSharedThreadPage}
			/>
		</div>
	{/if}
	<slot></slot>
</div>

<style>
	@media print {
		.print-hidden {
			display: none !important;
		}
	}
</style>
