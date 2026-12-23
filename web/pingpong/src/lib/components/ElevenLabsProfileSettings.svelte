<script lang="ts">
	import { Button, Checkbox, Helper, Input, Label } from 'flowbite-svelte';
	import type { ElevenLabsTTSModel, ElevenLabsTTSProfile } from '#lib/api.ts';

	export let id: string;
	export let title: string;
	export let description: string;
	export let profile: ElevenLabsTTSProfile;
	export let disabled = false;
	export let previewing = false;
	export let previewDisabled = false;
	export let sampleText = '';
	export let sampleAudioSrc = '';
	export let previewError = '';
	export let onPreview: () => void;

	const models: { value: ElevenLabsTTSModel; name: string; description: string }[] = [
		{
			value: 'eleven_multilingual_v2',
			name: 'Multilingual v2',
			description: 'Consistent speech for long-form narration. 29 languages.'
		},
		{
			value: 'eleven_flash_v2_5',
			name: 'Flash v2.5',
			description: 'Fast speech optimized for real time. 32 languages.'
		},
		{
			value: 'eleven_v3',
			name: 'Eleven v3',
			description: 'Rich, expressive speech with contextual delivery. 74 languages.'
		},
		{
			value: 'eleven_v3_conversational',
			name: 'v3 Conversational',
			description: 'Expressive speech optimized for real time. 74 languages.'
		},
		{
			value: 'eleven_v4',
			name: 'Eleven v4',
			description: 'High-quality expressive speech with native IPA pronunciation. 90+ languages.'
		},
		{
			value: 'eleven_v4_turbo',
			name: 'v4 Turbo',
			description: 'Expressive v4 speech optimized for real time. 90+ languages.'
		}
	];
	$: isV4 = profile.model === 'eleven_v4' || profile.model === 'eleven_v4_turbo';

	const selectModel = (model: ElevenLabsTTSModel) => {
		profile = { ...profile, model };
	};
	const updateNumber = (
		field: 'stability' | 'similarity_boost' | 'clone_strength' | 'style' | 'speed',
		value: number
	) => {
		if (Number.isNaN(value)) return;
		profile = { ...profile, [field]: value };
	};
</script>

<section class="rounded-lg border border-gray-200 bg-white p-4">
	<div class="mb-3 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
		<div>
			<div class="text-sm font-medium text-gray-900">{title}</div>
			<Helper>{description}</Helper>
		</div>
		<Button
			type="button"
			color="light"
			class="w-full shrink-0 sm:w-auto"
			disabled={disabled || previewDisabled || previewing}
			onclick={onPreview}>{previewing ? 'Generating…' : 'Preview'}</Button
		>
	</div>

	{#if previewError}
		<div class="pb-3 text-sm text-red-700">{previewError}</div>
	{/if}
	{#if sampleAudioSrc}
		<div class="pb-3">
			<div class="mb-1 text-sm text-gray-700">Sample phrase: “{sampleText}”</div>
			<audio controls preload="auto" src={sampleAudioSrc} class="w-full"></audio>
		</div>
	{/if}

	<div
		class="flex flex-col items-stretch gap-2 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
	>
		<div class="min-w-0">
			<Label for={`${id}-model`}>Model</Label>
			<Helper class="pt-1">
				{models.find((model) => model.value === profile.model)?.description}
			</Helper>
		</div>
		<div
			id={`${id}-model`}
			role="radiogroup"
			aria-label={`${title} model`}
			class="grid w-full shrink-0 grid-cols-2 self-end rounded-lg border border-gray-300 bg-gray-100 p-1 sm:w-64"
		>
			{#each models as model (model.value)}
				<button
					type="button"
					role="radio"
					aria-checked={profile.model === model.value}
					class={`rounded-md px-2 py-1.5 text-xs font-medium ${profile.model === model.value ? 'bg-white text-blue-700 shadow-sm' : 'text-gray-600'}`}
					{disabled}
					onclick={() => selectModel(model.value)}>{model.name}</button
				>
			{/each}
		</div>
	</div>

	<div class="mt-4 grid gap-4 md:grid-cols-2">
		<div>
			<Label for={`${id}-stability`}>Stability</Label>
			<Input
				id={`${id}-stability`}
				type="number"
				min="0"
				max="1"
				step="0.05"
				value={profile.stability}
				{disabled}
				oninput={(event) => updateNumber('stability', event.currentTarget.valueAsNumber)}
			/>
		</div>
		<div>
			<Label for={`${id}-similarity`}>Similarity boost</Label>
			<Input
				id={`${id}-similarity`}
				type="number"
				min="0"
				max="1"
				step="0.05"
				value={profile.similarity_boost}
				{disabled}
				oninput={(event) => updateNumber('similarity_boost', event.currentTarget.valueAsNumber)}
			/>
		</div>
		{#if isV4}
			<div>
				<Label for={`${id}-clone-strength`}>Clone strength</Label>
				<Input
					id={`${id}-clone-strength`}
					type="number"
					min="0"
					max="1"
					step="0.05"
					value={profile.clone_strength ?? 0}
					{disabled}
					oninput={(event) => updateNumber('clone_strength', event.currentTarget.valueAsNumber)}
				/>
				<Helper class="pt-1">
					Only applies to Professional Voice Clones fine-tuned for this model. Higher values match
					the training samples more closely.
				</Helper>
			</div>
		{:else}
			<div>
				<Label for={`${id}-speed`}>Voice speed</Label>
				<Input
					id={`${id}-speed`}
					type="number"
					min="0.7"
					max="1.2"
					step="0.05"
					value={profile.speed}
					{disabled}
					oninput={(event) => updateNumber('speed', event.currentTarget.valueAsNumber)}
				/>
			</div>
			<div>
				<Label for={`${id}-style`}>Style exaggeration</Label>
				<Input
					id={`${id}-style`}
					type="number"
					min="0"
					max="1"
					step="0.05"
					value={profile.style}
					{disabled}
					oninput={(event) => updateNumber('style', event.currentTarget.valueAsNumber)}
				/>
			</div>
		{/if}
	</div>
	{#if !isV4}
		<div class="mt-3">
			<Checkbox
				id={`${id}-speaker-boost`}
				checked={profile.use_speaker_boost}
				{disabled}
				onchange={(event) =>
					(profile = { ...profile, use_speaker_boost: event.currentTarget.checked })}
				>Speaker boost</Checkbox
			>
		</div>
	{/if}
</section>
