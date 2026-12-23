<script lang="ts">
	import { Heading, P } from 'flowbite-svelte';
	import { headerState } from '#lib/stores/header.ts';

	export let data;
	$: isNewHeaderLayout = data.forceCollapsedLayout && data.forceShowSidebarButton;

	$: if (isNewHeaderLayout) {
		headerState.set({
			kind: 'nongroup',
			props: {
				title: 'Privacy Statement'
			}
		});
	}
</script>

<div class="about flex flex-col gap-4 px-12 py-12 {isNewHeaderLayout ? 'pt-6' : ''}">
	{#if !isNewHeaderLayout}
		<div class="text-center">
			<Heading
				tag="h2"
				class="mt-4 mb-3"
				customSize="text-4xl font-extrabold md:text-5xl lg:text-6xl"
				>Privacy Statement
			</Heading>
		</div>
	{/if}
	<div>
		<P
			>PingPong is developed and operated by the Harvard Kennedy School. Your use of PingPong is
			covered by the Harvard University Umbrella Privacy Statement, which explains what personal
			data Harvard collects, how it is used and shared, how long it is kept, and the rights you may
			have.</P
		>
	</div>
	<div>
		<P>
			<a
				href="https://privsec.harvard.edu/harvard-university-umbrella-privacy-statement"
				rel="noopener noreferrer"
				class="underline"
				target="_blank">Read the Harvard University Umbrella Privacy Statement</a
			>
		</P>
	</div>
	<div>
		<P
			>If you use PingPong through a platform or website outside Harvard Kennedy School, that
			platform or website’s privacy statement may also apply.</P
		>
	</div>
</div>
