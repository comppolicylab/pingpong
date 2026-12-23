<script lang="ts">
	import '../app.css';
	import Sidebar from '../lib/components/Sidebar.svelte';
	import Main from '#lib/components/Main.svelte';
	import { SvelteToast } from '@zerodevx/svelte-toast';
	import { onMount } from 'svelte';
	import { detectBrowser } from '#lib/stores/general.ts';
	import { headerState } from '#lib/stores/header.ts';
	import ThreadHeader from '#lib/components/ThreadHeader.svelte';
	import NonGroupHeader from '#lib/components/NonGroupHeader.svelte';

	export let data;

	onMount(() => {
		try {
			detectBrowser();
		} finally {
			document.getElementById('loading-screen')?.remove();
		}
	});

	$: showSidebar =
		((data.me &&
			data.me.user &&
			!data.needsOnboarding &&
			(!data.needsAgreements || !data.doNotShowSidebar)) ||
			(data.isPublicPage && !data.doNotShowSidebar) ||
			data.isSharedAssistantPage ||
			data.isSharedThreadPage) &&
		!data.doNotShowSidebar;
	$: showStatusPage = data.me?.user;
	$: showBackground = data.isSharedAssistantPage || data.isSharedThreadPage;
	$: forceCollapsedLayout = data.forceCollapsedLayout;
	$: forceShowSidebarButton = data.forceShowSidebarButton;
	$: isNewHeaderLayout = forceCollapsedLayout && forceShowSidebarButton;

	$: simpleView = data.simpleView;
	$: if (typeof document !== 'undefined') {
		document.body.classList.toggle('simple-view', simpleView);
		document.documentElement.classList.toggle('lti-register', data.isLTIRegister);
	}
</script>

<SvelteToast />
{#if data.isOpenAccess}
	<slot />
{:else if simpleView}
	<Main {data} {simpleView}>
		<slot />
	</Main>
{:else if showSidebar}
	<div
		class="flex h-full w-full md:h-[calc(100vh-3rem)] {isNewHeaderLayout
			? 'md:gap-4'
			: 'mx-auto max-w-screen-2xl lg:gap-4'}"
	>
		<div
			class="sidebar min-w-0 shrink-0 grow-0 {isNewHeaderLayout
				? 'basis-16 md:basis-[320px]'
				: 'basis-[320px]'}"
		>
			<Sidebar {data} />
		</div>
		<div class="main-content flex min-w-0 shrink grow flex-col">
			{#if isNewHeaderLayout && $headerState.kind !== 'none'}
				<div class="-mt-8 mr-4 shrink-0 print:!hidden">
					{#if $headerState.kind === 'thread'}
						<ThreadHeader {...$headerState.props} />
					{:else if $headerState.kind === 'nongroup'}
						<NonGroupHeader {...$headerState.props} />
					{/if}
				</div>
			{/if}
			<Main {isNewHeaderLayout} {data}>
				<slot />
			</Main>
		</div>
	</div>
	{#if showStatusPage && data.hasNonComponentIncidents}
		<script src="https://pingpong-hks.statuspage.io/embed/script.js"></script>
	{/if}
{:else if showBackground}
	<Main {data}>
		<slot />
	</Main>
{:else}
	<slot />
{/if}

<style lang="css">
	:root {
		--toastBackground: #22c55e;
		--toastBorderRadius: 0.5rem;
		--toastBarBackground: #1d9e48;
	}

	@media print {
		.sidebar {
			display: none !important;
		}
		.main-content {
			flex-basis: 100% !important;
			max-width: 100% !important;
		}
	}
</style>
