<script lang="ts">
	import { invalidateAll } from '$app/navigation';
	import { copy } from 'svelte-copy';
	import {
		Button,
		Heading,
		Helper,
		Input,
		Label,
		Textarea,
		Toggle,
		Badge,
		Card,
		MultiSelect
	} from 'flowbite-svelte';
	import {
		ArrowRightOutline,
		CheckCircleSolid,
		CloseCircleSolid,
		DownloadOutline,
		FileCopyOutline
	} from 'flowbite-svelte-icons';
	import PageHeader from '#lib/components/PageHeader.svelte';
	import * as api from '#lib/api.ts';
	import { happyToast, sadToast } from '#lib/toast.ts';
	import { loading } from '#lib/stores/general.ts';
	import { resolve } from '$app/paths';
	import { headerState } from '#lib/stores/header.ts';

	export let data;

	let registration: api.LTIRegistrationDetail = data.registration;
	let availableInstitutions: api.Institution[] = data.availableInstitutions;

	// Editable fields
	let draftFriendlyName = registration.friendly_name || '';
	let draftAdminName = registration.admin_name || '';
	let draftAdminEmail = registration.admin_email || '';
	let draftInternalNotes = registration.internal_notes || '';
	let draftReviewNotes = registration.review_notes || '';
	let selectedInstitutionIds: number[] = registration.institutions.map((i) => i.id);

	// Loading states
	let saving = false;
	let settingStatus = false;
	let togglingEnabled = false;
	let savingInstitutions = false;
	let acceptingManualRegistration = false;
	let draftClientId = registration.client_id || '';
	const actionButtonClass =
		'flex items-center gap-2 rounded-full border border-blue-dark-40 bg-white px-3 py-1.5 text-xs font-medium text-blue-dark-40 transition-all hover:bg-blue-dark-40 hover:text-white';

	$: institutionOptions = availableInstitutions.map((inst) => ({
		value: inst.id,
		name: inst.name
	}));
	$: isNewHeaderLayout = data.forceCollapsedLayout && data.forceShowSidebarButton;

	// Update props reactively when data changes
	$: if (isNewHeaderLayout) {
		headerState.set({
			kind: 'nongroup',
			props: {
				title: 'LTI Registration',
				redirectUrl: '/admin/lti',
				redirectName: 'All Registrations'
			}
		});
	}

	const getStatusBadge = (currentRegistration: api.LTIRegistrationDetail) => {
		if (currentRegistration.registration_method === 'manual' && !currentRegistration.client_id) {
			return { color: 'yellow' as const, text: 'Awaiting client ID' };
		}
		switch (currentRegistration.review_status) {
			case 'approved':
				return { color: 'green' as const, text: 'Approved' };
			case 'rejected':
				return { color: 'red' as const, text: 'Rejected' };
			case 'pending':
			default:
				return { color: 'yellow' as const, text: 'Pending Review' };
		}
	};

	const formatDate = (dateStr: string | null) => {
		if (!dateStr) return 'N/A';
		return new Date(dateStr).toLocaleString('en-US', {
			year: 'numeric',
			month: 'short',
			day: 'numeric',
			hour: '2-digit',
			minute: '2-digit'
		});
	};

	const formatJson = (jsonStr: string | null): string => {
		if (!jsonStr) return 'No data available';
		try {
			const parsed = JSON.parse(jsonStr);
			return JSON.stringify(parsed, null, 2);
		} catch {
			return jsonStr;
		}
	};

	const formatManualConfiguration = (jsonStr: string | null): string => {
		if (!jsonStr) return 'No data available';
		try {
			const parsed = JSON.parse(jsonStr);
			if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
				delete parsed.deployment_id;
			}
			return JSON.stringify(parsed, null, 2);
		} catch {
			return jsonStr;
		}
	};

	const downloadManualConfiguration = () => {
		const blob = new Blob([`${manualConfiguration}\n`], { type: 'application/json' });
		const objectUrl = URL.createObjectURL(blob);
		const anchor = document.createElement('a');
		const filename = (registration.friendly_name || 'pingpong-canvas-lti')
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, '-')
			.replace(/^-|-$/g, '');
		anchor.href = objectUrl;
		anchor.download = `${filename || 'pingpong-canvas-lti'}.json`;
		anchor.click();
		URL.revokeObjectURL(objectUrl);
		happyToast('Canvas configuration downloaded');
	};

	const getReviewerName = (reviewer: api.LTIRegistrationReviewer | null) => {
		if (!reviewer) return 'Not yet reviewed';
		if (reviewer.display_name) return reviewer.display_name;
		if (reviewer.first_name && reviewer.last_name)
			return `${reviewer.first_name} ${reviewer.last_name}`;
		if (reviewer.first_name) return reviewer.first_name;
		return reviewer.email || 'Unknown';
	};

	const refresh = async () => {
		const [regResponse, instResponse] = await Promise.all([
			api.getLTIRegistration(fetch, registration.id).then(api.expandResponse),
			api.getInstitutionsWithDefaultAPIKey(fetch).then(api.expandResponse)
		]);
		if (regResponse.error || !regResponse.data) {
			sadToast(regResponse.error?.detail || 'Unable to refresh registration');
			return;
		}
		if (instResponse.error || !instResponse.data) {
			sadToast(instResponse.error?.detail || 'Unable to refresh institutions');
			return;
		}
		registration = regResponse.data;
		availableInstitutions = instResponse.data.institutions;
		draftFriendlyName = registration.friendly_name || '';
		draftAdminName = registration.admin_name || '';
		draftAdminEmail = registration.admin_email || '';
		draftInternalNotes = registration.internal_notes || '';
		draftReviewNotes = registration.review_notes || '';
		selectedInstitutionIds = registration.institutions.map((i) => i.id);
		draftClientId = registration.client_id || '';
	};

	const acceptManualRegistration = async () => {
		if (acceptingManualRegistration || !draftClientId.trim()) return;
		acceptingManualRegistration = true;
		try {
			const response = api.expandResponse(
				await api.acceptManualLTIRegistration(fetch, registration.id, {
					client_id: draftClientId.trim()
				})
			);
			if (response.error) {
				sadToast(response.error.detail || 'Could not activate manual registration');
				return;
			}
			happyToast('Manual registration activated');
			await refresh();
			await invalidateAll();
		} catch (err) {
			console.error(err);
			sadToast('Could not activate manual registration');
		} finally {
			acceptingManualRegistration = false;
		}
	};

	const saveChanges = async () => {
		if ($loading || saving) return;
		saving = true;
		try {
			const response = api.expandResponse(
				await api.updateLTIRegistration(fetch, registration.id, {
					friendly_name: draftFriendlyName || null,
					admin_name: draftAdminName || null,
					admin_email: draftAdminEmail || null,
					internal_notes: draftInternalNotes || null,
					review_notes: draftReviewNotes || null
				})
			);
			if (response.error) {
				sadToast(response.error.detail || 'Could not save changes');
				return;
			}
			happyToast('Changes saved');
			await refresh();
			await invalidateAll();
		} catch (err) {
			console.error(err);
			sadToast('Could not save changes');
		} finally {
			saving = false;
		}
	};

	const saveInstitutions = async () => {
		if ($loading || savingInstitutions) return;
		savingInstitutions = true;
		try {
			const response = api.expandResponse(
				await api.setLTIRegistrationInstitutions(fetch, registration.id, {
					institution_ids: selectedInstitutionIds
				})
			);
			if (response.error) {
				sadToast(response.error.detail || 'Could not save institutions');
				return;
			}
			happyToast('Institutions updated');
			await refresh();
			await invalidateAll();
		} catch (err) {
			console.error(err);
			sadToast('Could not save institutions');
		} finally {
			savingInstitutions = false;
		}
	};

	const setStatus = async (status: api.LTIRegistrationReviewStatus) => {
		if ($loading || settingStatus) return;
		settingStatus = true;
		try {
			const response = api.expandResponse(
				await api.setLTIRegistrationStatus(fetch, registration.id, { review_status: status })
			);
			if (response.error) {
				sadToast(response.error.detail || 'Could not update status');
				return;
			}
			happyToast(`Registration ${status}`);
			await refresh();
			await invalidateAll();
		} catch (err) {
			console.error(err);
			sadToast('Could not update status');
		} finally {
			settingStatus = false;
		}
	};

	const toggleEnabled = async () => {
		if ($loading || togglingEnabled) return;
		togglingEnabled = true;
		const newEnabled = !registration.enabled;
		try {
			const response = api.expandResponse(
				await api.setLTIRegistrationEnabled(fetch, registration.id, { enabled: newEnabled })
			);
			if (response.error) {
				sadToast(response.error.detail || 'Could not update enabled status');
				return;
			}
			happyToast(newEnabled ? 'Integration enabled' : 'Integration disabled');
			await refresh();
		} catch (err) {
			console.error(err);
			sadToast('Could not update enabled status');
		} finally {
			togglingEnabled = false;
		}
	};

	$: statusBadge = getStatusBadge(registration);
	$: isManualRegistration = registration.registration_method === 'manual';
	$: manualConfiguration = formatManualConfiguration(registration.registration_data);
	$: hasChanges =
		draftFriendlyName !== (registration.friendly_name || '') ||
		draftAdminName !== (registration.admin_name || '') ||
		draftAdminEmail !== (registration.admin_email || '') ||
		draftInternalNotes !== (registration.internal_notes || '') ||
		draftReviewNotes !== (registration.review_notes || '');

	$: currentInstitutionIds = registration.institutions.map((i) => i.id);
	$: hasInstitutionChanges =
		selectedInstitutionIds.length !== currentInstitutionIds.length ||
		selectedInstitutionIds.some((id) => !currentInstitutionIds.includes(id));
</script>

<div class="relative flex h-full w-full flex-col">
	{#if !isNewHeaderLayout}
		<PageHeader>
			<div slot="left">
				<h2 class="text-color-blue-dark-50 px-4 py-3 font-serif text-3xl font-bold">
					LTI Registration
				</h2>
			</div>
			<div slot="right">
				<a
					href={resolve('admin/lti')}
					class="flex items-center gap-2 rounded-full bg-white p-2 px-4 text-sm font-medium text-blue-dark-50 transition-all hover:bg-blue-dark-40 hover:text-white"
				>
					All Registrations
					<ArrowRightOutline size="md" class="text-orange" />
				</a>
			</div>
		</PageHeader>
	{/if}

	<div class="w-full space-y-8 p-12">
		<div class="mb-4 flex flex-row flex-wrap items-center justify-between gap-y-4">
			<div class="flex items-center gap-4">
				<Heading
					tag="h2"
					class="text-dark-blue-40 max-w-max shrink-0 font-serif text-3xl font-medium"
				>
					{registration.friendly_name || registration.canvas_account_name || 'LTI Registration'}
				</Heading>
				<Badge color={statusBadge.color} class="text-sm">{statusBadge.text}</Badge>
			</div>
			<div class="flex items-center gap-3">
				<span class="text-sm text-gray-600">Enabled:</span>
				<Toggle
					checked={registration.enabled}
					disabled={togglingEnabled || registration.review_status !== 'approved'}
					color="blue"
					onchange={toggleEnabled}
				/>
				{#if registration.review_status !== 'approved'}
					<span class="text-xs text-gray-400">Must be approved first</span>
				{/if}
			</div>
		</div>

		{#if isManualRegistration}
			<div class="max-w-3xl space-y-4">
				<Heading tag="h3" class="text-dark-blue-40 font-serif text-xl font-medium">
					Canvas Configuration
				</Heading>
				<Helper>
					Send the JSON or URL to the Canvas admin, then enter the client ID Canvas returns.
				</Helper>

				<div>
					<div class="mb-2 flex items-center justify-between gap-3">
						<Label>Configuration JSON</Label>
						<div class="flex gap-2">
							<button
								type="button"
								class={actionButtonClass}
								onclick={() => {}}
								use:copy={{
									text: manualConfiguration,
									onCopy: () => happyToast('Copied')
								}}
							>
								<FileCopyOutline class="h-4 w-4" />Copy
							</button>
							<button type="button" class={actionButtonClass} onclick={downloadManualConfiguration}>
								<DownloadOutline class="h-4 w-4" />Download
							</button>
						</div>
					</div>
					<pre
						class="max-h-96 overflow-x-auto overflow-y-auto rounded-lg bg-gray-50 p-4 text-xs whitespace-pre-wrap text-gray-700">{manualConfiguration}</pre>
				</div>

				{#if registration.manual_configuration_url}
					<div>
						<div class="mb-2 flex items-center justify-between gap-3">
							<Label for="manual-configuration-url">Configuration URL</Label>
							<button
								type="button"
								class={actionButtonClass}
								onclick={() => {}}
								use:copy={{
									text: registration.manual_configuration_url,
									onCopy: () => happyToast('Copied')
								}}
							>
								<FileCopyOutline class="h-4 w-4" />Copy
							</button>
						</div>
						<Input
							id="manual-configuration-url"
							value={registration.manual_configuration_url}
							readonly
							class="font-mono text-xs"
						/>
					</div>
				{/if}

				{#if !registration.client_id}
					<div>
						<Label for="manual-client-id" class="mb-1">Canvas Client ID</Label>
						<Helper class="mb-2">Entering the client ID activates this registration.</Helper>
						<Input
							id="manual-client-id"
							bind:value={draftClientId}
							placeholder="e.g., 17000000000042"
							disabled={acceptingManualRegistration}
						/>
						<div class="flex justify-end pt-4">
							<Button
								class="rounded-full bg-orange text-white hover:bg-orange-dark"
								disabled={acceptingManualRegistration || !draftClientId.trim()}
								onclick={acceptManualRegistration}
							>
								Activate
							</Button>
						</div>
					</div>
				{/if}
			</div>
		{/if}

		<!-- Status Actions -->
		<Card class="max-w-3xl">
			<Heading tag="h4" class="mb-4 text-lg font-medium text-gray-900">Review Actions</Heading>
			<div class="flex flex-wrap gap-3">
				<Button
					color="green"
					disabled={settingStatus ||
						registration.review_status === 'approved' ||
						!registration.client_id}
					onclick={() => setStatus('approved')}
					class="flex items-center gap-2"
				>
					<CheckCircleSolid size="sm" />
					Approve
				</Button>
				<Button
					color="red"
					disabled={settingStatus || registration.review_status === 'rejected'}
					onclick={() => setStatus('rejected')}
					class="flex items-center gap-2"
				>
					<CloseCircleSolid size="sm" />
					Reject
				</Button>
				<Button
					color="light"
					disabled={settingStatus || registration.review_status === 'pending'}
					onclick={() => setStatus('pending')}
				>
					Reset to Pending
				</Button>
			</div>
			{#if registration.review_by}
				<p class="mt-3 text-sm text-gray-500">
					Last reviewed by: {getReviewerName(registration.review_by)}
				</p>
			{/if}
		</Card>

		<!-- Editable Fields -->
		<div class="max-w-3xl space-y-6">
			<Heading tag="h3" class="text-dark-blue-40 font-serif text-xl font-medium">
				Registration Details
			</Heading>

			<div>
				<Label for="friendly-name" class="mb-1">Friendly Name</Label>
				<Helper class="mb-2">A human-readable name for this integration.</Helper>
				<Input
					type="text"
					name="friendly-name"
					id="friendly-name"
					placeholder="e.g., Stanford Canvas"
					bind:value={draftFriendlyName}
					disabled={$loading || saving}
				/>
			</div>

			<div>
				<Label for="admin-name" class="mb-1">Admin Contact Name</Label>
				<Input
					type="text"
					name="admin-name"
					id="admin-name"
					placeholder="Contact person name"
					bind:value={draftAdminName}
					disabled={$loading || saving}
				/>
			</div>

			<div>
				<Label for="admin-email" class="mb-1">Admin Contact Email</Label>
				<Input
					type="email"
					name="admin-email"
					id="admin-email"
					placeholder="admin@university.edu"
					bind:value={draftAdminEmail}
					disabled={$loading || saving}
				/>
			</div>

			<div>
				<Label for="internal-notes" class="mb-1">Internal Notes</Label>
				<Helper class="mb-2">Private notes visible only to admins.</Helper>
				<Textarea
					id="internal-notes"
					name="internal-notes"
					rows={4}
					placeholder="Internal notes about this integration..."
					bind:value={draftInternalNotes}
					disabled={$loading || saving}
				/>
			</div>

			<div>
				<Label for="review-notes" class="mb-1">Review Notes</Label>
				<Helper class="mb-2">Notes about the review decision.</Helper>
				<Textarea
					id="review-notes"
					name="review-notes"
					rows={4}
					placeholder="Reason for approval/rejection..."
					bind:value={draftReviewNotes}
					disabled={$loading || saving}
				/>
			</div>

			<div class="flex justify-end pt-4">
				<Button
					class="rounded-full bg-orange text-white hover:bg-orange-dark"
					disabled={saving || !hasChanges}
					onclick={saveChanges}
				>
					Save Changes
				</Button>
			</div>
		</div>

		<!-- Associated Institutions -->
		<div class="max-w-3xl space-y-4">
			<Heading tag="h3" class="text-dark-blue-40 font-serif text-xl font-medium">
				Associated Institutions
			</Heading>
			<Helper class="mb-2">
				Select institutions that can use this LTI integration. Only institutions with a default API
				key configured are available.
			</Helper>
			{#if institutionOptions.length === 0}
				<p class="text-sm text-gray-500">
					No institutions with default API keys available. Configure a default API key for an
					institution first.
				</p>
			{:else}
				<MultiSelect
					items={institutionOptions}
					bind:value={selectedInstitutionIds}
					placeholder="Select institutions..."
					disabled={$loading || savingInstitutions}
				/>
				<div class="flex justify-end pt-2">
					<Button
						class="rounded-full bg-orange text-white hover:bg-orange-dark"
						disabled={savingInstitutions || !hasInstitutionChanges}
						onclick={saveInstitutions}
					>
						Save Institutions
					</Button>
				</div>
			{/if}
		</div>

		<!-- Technical Details (Read-only) -->
		<div class="flex flex-col gap-4">
			<Heading tag="h3" class="text-dark-blue-40 font-serif text-xl font-medium">
				Technical Information
			</Heading>

			<Card size="none">
				<div class="grid grid-cols-1 gap-4 text-sm md:grid-cols-2">
					<div>
						<span class="font-medium text-gray-700">Issuer:</span>
						<p class="break-all text-gray-600">{registration.issuer}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">Client ID:</span>
						<p class="break-all text-gray-600">{registration.client_id || 'N/A'}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">LMS Platform:</span>
						<p class="text-gray-600">{registration.lms_platform || 'Unknown'}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">Canvas Account:</span>
						<p class="text-gray-600">{registration.canvas_account_name || 'N/A'}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">Token Algorithm:</span>
						<p class="text-gray-600">{registration.token_algorithm}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">LTI Classes:</span>
						<p class="text-gray-600">{registration.lti_classes_count} classes linked</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">Created:</span>
						<p class="text-gray-600">{formatDate(registration.created)}</p>
					</div>
					<div>
						<span class="font-medium text-gray-700">Last Updated:</span>
						<p class="text-gray-600">{formatDate(registration.updated)}</p>
					</div>
				</div>
			</Card>

			<Card size="none">
				<Heading tag="h4" class="mb-3 text-base font-medium text-gray-900"
					>OpenID Configuration</Heading
				>
				<pre
					class="max-h-96 overflow-x-auto overflow-y-auto rounded-lg bg-gray-50 p-4 text-xs whitespace-pre-wrap text-gray-700">{formatJson(
						registration.openid_configuration
					)}</pre>
			</Card>

			<Card size="none">
				<Heading tag="h4" class="mb-3 text-base font-medium text-gray-900"
					>Registration Data</Heading
				>
				<pre
					class="max-h-96 overflow-x-auto overflow-y-auto rounded-lg bg-gray-50 p-4 text-xs whitespace-pre-wrap text-gray-700">{formatJson(
						registration.registration_data
					)}</pre>
			</Card>
		</div>
	</div>
</div>
