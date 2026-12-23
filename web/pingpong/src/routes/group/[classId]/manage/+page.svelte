<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { fade } from 'svelte/transition';
	import { writable } from 'svelte/store';
	import type { Readable, Writable } from 'svelte/store';
	import { resolve } from '$app/paths';
	import dayjs from '#lib/time.ts';
	import * as api from '#lib/api.ts';
	import type { FileUploadInfo, ServerFile, LMSClass as CanvasClass } from '#lib/api.ts';
	import {
		Button,
		ButtonGroup,
		Checkbox,
		Helper,
		Modal,
		Secondary,
		Heading,
		Label,
		Input,
		Tooltip,
		Select,
		InputAddon,
		Alert,
		Spinner,
		Dropdown,
		DropdownDivider,
		DropdownItem,
		Radio,
		Accordion,
		AccordionItem
	} from 'flowbite-svelte';
	import BulkAddUsers from '#lib/components/BulkAddUsers.svelte';
	import CanvasLogo from '#lib/components/CanvasLogo.svelte';
	import ViewUsers from '#lib/components/ViewUsers.svelte';
	import FileUpload from '#lib/components/FileUpload.svelte';
	import FilePlaceholder from '#lib/components/FilePlaceholder.svelte';
	import Info from '#lib/components/Info.svelte';
	import {
		PenOutline,
		CloudArrowUpOutline,
		LinkOutline,
		RefreshOutline,
		ChevronDownOutline,
		ShareAllOutline,
		TrashBinOutline,
		EnvelopeOutline,
		SortHorizontalOutline,
		AdjustmentsHorizontalOutline,
		UserRemoveSolid,
		FileLinesOutline,
		ExclamationCircleOutline,
		LockSolid,
		CheckCircleOutline,
		GlobeOutline,
		EyeSlashOutline,
		ArrowRightOutline,
		RectangleListOutline,
		EnvelopeOpenSolid,
		FileCopyOutline,
		ArchiveOutline,
		ChevronSortOutline,
		QuestionCircleOutline,
		LinkBreakOutline,
		CloseOutline
	} from 'flowbite-svelte-icons';
	import { sadToast, happyToast } from '#lib/toast.ts';
	import { humanSize } from '#lib/size.ts';
	import { goto, invalidateAll, afterNavigate, onNavigate } from '$app/navigation';
	import { browser } from '$app/env';
	import { submitParentForm } from '#lib/form.ts';
	import { page } from '#lib/stores/page.ts';
	import { loading, loadingMessage } from '#lib/stores/general.ts';
	import DropdownContainer from '#lib/components/DropdownContainer.svelte';
	import CanvasClassDropdownOptions from '#lib/components/CanvasClassDropdownOptions.svelte';
	import PermissionsTable from '#lib/components/PermissionsTable.svelte';
	import CanvasDisconnectModal from '#lib/components/CanvasDisconnectModal.svelte';
	import ConfirmationModal from '#lib/components/ConfirmationModal.svelte';
	import OpenAILogo from '#lib/components/OpenAILogo.svelte';
	import AzureLogo from '#lib/components/AzureLogo.svelte';
	import ElevenLabsLogo from '#lib/components/ElevenLabsLogo.svelte';
	import GeminiLogo from '#lib/components/GeminiLogo.svelte';
	import DropdownBadge from '#lib/components/DropdownBadge.svelte';
	import CloneClassModal from '#lib/components/CloneClassModal.svelte';
	import CourseBridgeSyncBadge from '#lib/components/CourseBridgeSyncBadge.svelte';

	/**
	 * Application data.
	 */
	export let data;

	/**
	 * Form submission.
	 */
	export let form;

	/**
	 * Max upload size as a nice string.
	 */
	$: maxUploadSize = humanSize(data.uploadInfo.class_file_max_size);

	const errorMessages: Record<number, string> = {
		1: 'We faced an issue when trying to sync with Canvas.',
		2: 'You denied the request for PingPong to access your Canvas account. Please try again.',
		3: 'Canvas is currently unable to complete the authorization request. Please try again later.',
		4: 'We received an invalid response from Canvas. Please try again.',
		5: 'We were unable to complete the authorization request with Canvas. Please try again.',
		6: 'We were unable to process your Thread Export link. Please generate a new one.',
		7: 'Your Thread Export link has expired. Please generate a new one.',
		8: 'You are not the authorized user to perform this action. Only the user that initiated the Thread Export can download the file.',
		9: 'We were unable to fetch your Thread Export file. Please try again.'
	};

	// Function to get error message from error code
	function getErrorMessage(errorCode: number) {
		return (
			errorMessages[errorCode] || 'An unknown error occurred while trying to sync with Canvas.'
		);
	}

	let summaryElement: HTMLElement;
	let manageContainer: HTMLElement;

	// Get the headerHeight store from context
	const headerHeightStore: Readable<number> = getContext('headerHeightStore');
	let headerHeight: number;
	headerHeightStore.subscribe((value) => {
		headerHeight = value;
	});

	onMount(() => {
		const errorCode = $page.url.searchParams.get('error_code');
		if (errorCode) {
			const errorMessage = getErrorMessage(parseInt(errorCode) || 0);
			sadToast(errorMessage);
		}
		if (data.apiKeyReadError) {
			sadToast(data.apiKeyReadError);
		}

		// If URL contains the section 'summary', scroll the manageContainer to the summaryElement
		const waitForHeaderHeight = () => {
			if (headerHeight > 0) {
				manageContainer.scrollTo({
					top: summaryElement.offsetTop - headerHeight,
					behavior: 'smooth'
				});
			} else {
				requestAnimationFrame(waitForHeaderHeight);
			}
		};

		const section = $page.url.searchParams.get('section');
		if (section === 'summary') {
			waitForHeaderHeight();
		}

		// Show an error if the form failed
		// TODO -- more universal way of showing validation errors
		if (!form || !form.$status) {
			return;
		}

		if (form.$status >= 400) {
			let msg = form.detail || 'An unknown error occurred';
			if (form?.field) {
				msg += ` (${form.field})`;
			}
			sadToast(msg);
		} else if (form.$status >= 200 && form.$status < 300) {
			happyToast('Success!');
		}
	});

	/**
	 * Format assistant permissions into a string for dropdown selector.
	 */
	const formatAssistantPermissions = (classData: api.Class | undefined) => {
		if (!classData) {
			return 'create:0,publish:0,upload:0';
		}

		let create = classData.any_can_create_assistant ? 1 : 0;
		let publish = classData.any_can_publish_assistant ? 1 : 0;
		let upload = classData.any_can_upload_class_file ? 1 : 0;

		return `create:${create},publish:${publish},upload:${upload}`;
	};

	/**
	 * Parse assistant permissions from a string.
	 */
	const parseAssistantPermissions = (permissions: string) => {
		let parts = permissions.split(',');
		let create = parts[0].split(':')[1] === '1';
		let publish = parts[1].split(':')[1] === '1';
		let upload = parts[2].split(':')[1] === '1';

		return {
			any_can_create_assistant: create,
			any_can_publish_assistant: publish,
			any_can_upload_class_file: upload
		};
	};
	let deleteModal = false;
	let cloneModal = false;
	let archiveModal = false;
	let exportThreadsModal = false;
	let exportThreadsRange: 'all' | 'filter' = 'all';
	let exportThreadsStartDate = '';
	let exportThreadsEndDate = '';
	let exportThreadsAssistantScope: 'all' | 'filter' = 'all';
	let exportThreadsSelectedAssistantIds: number[] = [];
	let customSummaryModal = false;
	let defaultDaysToSummarize = 7;
	let daysToSummarize = defaultDaysToSummarize;
	let usersModalOpen = false;
	let anyCanPublishThread = data?.class.any_can_publish_thread || false;
	let anyCanShareAssistant = data?.class.any_can_share_assistant || false;
	let presignedUrlExpiration = data?.class.download_link_expiration || null;
	let makePrivate = data?.class.private || false;
	$: groupArchived = !!data?.class.archived;
	let assistantPermissions = formatAssistantPermissions(data?.class);
	const asstPermOptions = [
		{ value: 'create:0,publish:0,upload:0', name: 'Do not allow members to create' },
		{ value: 'create:1,publish:0,upload:1', name: 'Members can create but not publish' },
		{ value: 'create:1,publish:1,upload:1', name: 'Members can create and publish' }
	];
	let availableInstitutions: api.Institution[] = [];
	let availableTransferInstitutions: api.Institution[] = [];
	let currentInstitutionId: number | null = null;
	$: availableInstitutions = (data?.admin?.canCreateClass || [])
		.slice()
		.sort((a, b) => a.name.localeCompare(b.name));
	$: currentInstitutionId = data?.class?.institution_id ?? null;
	$: availableTransferInstitutions = availableInstitutions.filter(
		(inst) => inst.id !== currentInstitutionId
	);
	let transferModal = false;
	let transferInstitutionId: number | null = null;
	$: {
		if (availableTransferInstitutions.length === 0) {
			transferInstitutionId = null;
		} else if (
			transferInstitutionId === null ||
			!availableTransferInstitutions.some((inst) => inst.id === transferInstitutionId)
		) {
			transferInstitutionId = availableTransferInstitutions[0].id;
		}
	}
	$: hasCreatePermissionForCurrent =
		currentInstitutionId !== null &&
		availableInstitutions.some((inst) => inst.id === currentInstitutionId);
	$: transferInstitutionOptions = availableTransferInstitutions.map((inst) => ({
		value: inst.id.toString(),
		name: inst.name
	}));
	let transferring = false;
	let anyCanPublishAssistant =
		parseAssistantPermissions(assistantPermissions).any_can_publish_assistant;

	// Check if the group has been rate limited by OpenAI recently
	$: lastRateLimitedAt = data?.class.last_rate_limited_at
		? dayjs().diff(dayjs(data.class.last_rate_limited_at), 'day') > 7
			? null
			: dayjs(data.class.last_rate_limited_at).format('MMMM D, YYYY [at] h:mma')
		: null;

	const featureCredentialConfigs: {
		purpose: api.ClassCredentialPurpose;
		title: string;
		description: string;
		provider: api.ClassCredentialProvider;
		providerLabel: string;
	}[] = [
		{
			purpose: 'lecture_video_manifest_generation',
			title: 'Video processing and question generation',
			description:
				'PingPong uses Google Gemini to process lecture videos you upload and generate comprehension questions based on their content.',
			provider: 'gemini',
			providerLabel: 'Google Gemini'
		},
		{
			purpose: 'lecture_video_narration_tts',
			title: 'Text-to-speech for video narration',
			description:
				"PingPong uses text-to-speech capabilities to generate transitions and other narration between lecture video snippets and questions. You'll select a voice when configuring the Lecture Video mode assistant.",
			provider: 'elevenlabs',
			providerLabel: 'ElevenLabs'
		}
	];
	const isFeatureCredentialConfigured = (
		provider: api.ClassCredentialProvider,
		hasGeminiCredential: boolean | undefined,
		hasElevenlabsCredential: boolean | undefined
	) => {
		switch (provider) {
			case 'gemini':
				return hasGeminiCredential === true;
			case 'elevenlabs':
				return hasElevenlabsCredential === true;
			default:
				return false;
		}
	};
	const providerDisplayName = (provider: string) =>
		provider === 'openai'
			? 'OpenAI'
			: provider === 'azure'
				? 'Azure'
				: provider === 'gemini'
					? 'Google Gemini'
					: provider === 'elevenlabs'
						? 'ElevenLabs'
						: provider;
	const parseDefaultKeyId = (value: string) => {
		const parsed = Number(value);
		return Number.isNaN(parsed) || !value ? null : parsed;
	};
	const formatDefaultKeyLabel = (key: api.DefaultAPIKey) =>
		`${key.name || providerDisplayName(key.provider)} (${key.redacted_key})`;
	const matchesProviders = (key: api.DefaultAPIKey, providers: string[]) =>
		providers.includes(key.provider);
	$: defaultKeys = data.defaultKeys || [];
	$: institutionDefaultKeyIds = new Set(
		[
			data.class.institution?.default_api_key_id,
			data.class.institution?.default_lv_narration_tts_api_key_id,
			data.class.institution?.default_lv_manifest_generation_api_key_id
		].filter((id): id is number => !!id)
	);
	const getGroupedDefaultKeys = (
		providers: string[],
		keys: api.DefaultAPIKey[],
		institutionIds: Set<number>
	) => {
		const filtered = keys.filter((key) => matchesProviders(key, providers));
		const institution = filtered.filter((key) => institutionIds.has(key.id));
		const general = filtered.filter((key) => !institutionIds.has(key.id));
		return { institution, general };
	};
	$: billingDefaultKeys = getGroupedDefaultKeys(
		['openai', 'azure'],
		defaultKeys,
		institutionDefaultKeyIds
	);
	$: hasBillingDefaultKeys =
		billingDefaultKeys.institution.length > 0 || billingDefaultKeys.general.length > 0;
	$: narrationDefaultKeys = getGroupedDefaultKeys(
		['elevenlabs'],
		defaultKeys,
		institutionDefaultKeyIds
	);
	$: manifestDefaultKeys = getGroupedDefaultKeys(['gemini'], defaultKeys, institutionDefaultKeyIds);
	let selectedBillingDefaultKeyId = '';
	let billingDefaultKeyDropdownOpen = false;
	let selectedDefaultKeysClassId = data.class.id;
	const selectBillingDefaultKey = (keyId: string) => {
		selectedBillingDefaultKeyId = keyId;
		billingDefaultKeyDropdownOpen = false;
		const key = defaultKeys.find((k) => k.id === Number(keyId));
		if (key) {
			apiProvider = key.provider;
		}
	};
	const clearBillingDefaultKey = () => {
		selectedBillingDefaultKeyId = '';
	};
	let selectedFeatureDefaultKeyIds: Record<api.ClassCredentialPurpose, string> = {
		lecture_video_manifest_generation: '',
		lecture_video_narration_tts: ''
	};
	const getSelectedDefaultKey = (selectedId: string) => {
		const parsedId = parseDefaultKeyId(selectedId);
		if (parsedId === null) {
			return null;
		}
		return defaultKeys.find((key) => key.id === parsedId) || null;
	};
	$: selectedBillingDefaultKey = getSelectedDefaultKey(selectedBillingDefaultKeyId);
	let featureDefaultKeyDropdownOpen: Record<string, boolean> = {};
	$: {
		if (data.class.id !== selectedDefaultKeysClassId) {
			selectedDefaultKeysClassId = data.class.id;
			selectedBillingDefaultKeyId = '';
			billingDefaultKeyDropdownOpen = false;
			selectedFeatureDefaultKeyIds = {
				lecture_video_manifest_generation: '',
				lecture_video_narration_tts: ''
			};
			featureDefaultKeyDropdownOpen = {};
		}
	}
	const selectFeatureDefaultKey = (purpose: api.ClassCredentialPurpose, keyId: string) => {
		selectedFeatureDefaultKeyIds = {
			...selectedFeatureDefaultKeyIds,
			[purpose]: keyId
		};
		featureDefaultKeyDropdownOpen = {
			...featureDefaultKeyDropdownOpen,
			[purpose]: false
		};
	};
	const clearFeatureDefaultKey = (purpose: api.ClassCredentialPurpose) => {
		selectedFeatureDefaultKeyIds = {
			...selectedFeatureDefaultKeyIds,
			[purpose]: ''
		};
	};
	let apiKey = data.apiKey || null;
	let loadedApiKey = data.apiKey || null;
	let loadedHasApiKey = !!data?.hasAPIKey;
	let loadedApiKeyClassId = data.class.id;
	$: hasApiKeyReadError = !!data.apiKeyReadError;
	$: classCredentialsLoaded = canViewApiKey && data.classCredentials !== undefined;
	$: classCredentials = data.classCredentials ?? [];
	const deriveCredentialState = (
		credentials: typeof classCredentials,
		purpose: string,
		fallbackFlag: boolean | undefined
	): boolean | undefined => {
		if (credentials.some((cc) => cc.purpose === purpose && !!cc.credential)) {
			return true;
		}
		if (hasApiKeyReadError) {
			return undefined;
		}
		return fallbackFlag ?? false;
	};
	$: hasGeminiCredential = deriveCredentialState(
		classCredentials,
		'lecture_video_manifest_generation',
		data?.hasGeminiCredential
	);
	$: hasElevenlabsCredential = deriveCredentialState(
		classCredentials,
		'lecture_video_narration_tts',
		data?.hasElevenlabsCredential
	);
	$: lectureVideoElevenlabsOnlyMode = !!data?.lectureVideoElevenlabsOnlyMode;
	$: visibleFeatureCredentialConfigs = lectureVideoElevenlabsOnlyMode
		? featureCredentialConfigs.filter(
				(featureCredential) => featureCredential.provider !== 'gemini'
			)
		: featureCredentialConfigs;
	$: allFeatureCredentialsConfigured = visibleFeatureCredentialConfigs.every((featureCredential) =>
		isFeatureCredentialConfigured(
			featureCredential.provider,
			hasGeminiCredential,
			hasElevenlabsCredential
		)
	);
	let apiProvider = data.apiKey?.provider || data.aiProvider || 'openai';
	$: configuredAiProvider = data.aiProvider ?? apiKey?.provider ?? null;
	let updatingClassCredentialPurpose: api.ClassCredentialPurpose | null = null;

	$: subscriptionInfo = data.subscription || null;

	let uploads = writable<FileUploadInfo[]>([]);
	const trashFiles = writable<number[]>([]);
	$: files = data?.files || [];
	$: allFiles = [
		...$uploads,
		...files.map((f) => ({
			state: 'success',
			progress: 100,
			file: { type: f.content_type, name: f.name },
			response: f,
			promise: Promise.resolve(f)
		}))
	]
		.filter((f) => !$trashFiles.includes((f.response as ServerFile)?.id))
		.sort((a, b) => {
			const aName = a.file?.name || (a.response as { name: string })?.name || '';
			const bName = b.file?.name || (b.response as { name: string })?.name || '';
			return aName.localeCompare(bName);
		}) as FileUploadInfo[];

	let hasApiKey = !!data?.hasAPIKey;
	$: {
		const nextApiKey = data.apiKey || null;
		const nextHasApiKey = !!data?.hasAPIKey;
		if (
			data.class.id !== loadedApiKeyClassId ||
			nextApiKey !== loadedApiKey ||
			nextHasApiKey !== loadedHasApiKey
		) {
			loadedApiKeyClassId = data.class.id;
			loadedApiKey = nextApiKey;
			loadedHasApiKey = nextHasApiKey;
			apiKey = nextApiKey;
			hasApiKey = nextHasApiKey;
			apiProvider = nextApiKey?.provider || data.aiProvider || 'openai';
		}
	}
	$: canExportThreads = !!data?.grants?.isAdmin || !!data?.grants?.isTeacher;
	$: canEditClassInfo = !!data?.grants?.canEditInfo;
	$: canManageClassUsers = !!data?.grants?.canManageUsers;
	$: canUploadClassFiles = !!data?.grants?.canUploadClassFiles;
	$: canViewApiKey = !!data?.grants?.canViewApiKey;
	let currentUserRole: api.Role | null;
	$: currentUserRole = data.grants?.isAdmin
		? 'admin'
		: data.grants?.isTeacher
			? 'teacher'
			: data.grants?.isStudent
				? 'student'
				: null;

	// Handle file deletion.
	const removeFile = async (evt: CustomEvent<FileUploadInfo>) => {
		const file = evt.detail;
		if (file.state === 'pending' || file.state === 'deleting') {
			return;
		} else if (file.state === 'error') {
			uploads.update((u) => u.filter((f) => f !== file));
		} else {
			$trashFiles = [...$trashFiles, (file.response as ServerFile).id];
			const result = await api.deleteFile(fetch, data.class.id, (file.response as ServerFile).id);
			if (result.$status >= 300) {
				$trashFiles = $trashFiles.filter((f) => f !== (file.response as ServerFile).id);
				sadToast(`Failed to delete file: ${result.detail || 'unknown error'}`);
			}
		}
	};

	// Handle adding new files
	const handleNewFiles = (evt: CustomEvent<Writable<FileUploadInfo[]>>) => {
		uploads = evt.detail;
	};

	// Submit file upload
	const uploadFile = (f: File, onProgress: (p: number) => void) => {
		return api.uploadFile(data.class.id, f, { onProgress });
	};

	/**
	 * Bulk add users to a class.
	 */
	let timesAdded = 0;
	const resetInterface = () => {
		invalidateAll();
		usersModalOpen = false;
		timesAdded++;
	};

	const updatingClass = writable(false);

	/**
	 * Save updates to class metadata and permissions.
	 */
	const updateClass = async (evt: SubmitEvent) => {
		evt.preventDefault();
		$updatingClass = true;

		const form = evt.target as HTMLFormElement;
		const formData = new FormData(form);
		const d = Object.fromEntries(formData.entries());

		const update: api.UpdateClassRequest = {
			name: d.name.toString(),
			term: d.term.toString(),
			any_can_publish_thread: d.any_can_publish_thread?.toString() === 'on',
			any_can_share_assistant: d.any_can_share_assistant?.toString() === 'on',
			private: makePrivate,
			...parseAssistantPermissions(d.asst_perm.toString())
		};

		const result = await api.updateClass(fetch, data.class.id, update);
		if (api.isErrorResponse(result)) {
			$updatingClass = false;
			let msg = result.detail || 'An unknown error occurred';
			sadToast(msg);
		} else {
			await invalidateAll();
			anyCanPublishThread = data?.class.any_can_publish_thread || false;
			anyCanShareAssistant = data?.class.any_can_share_assistant || false;
			assistantPermissions = formatAssistantPermissions(data?.class);
			anyCanPublishAssistant =
				parseAssistantPermissions(assistantPermissions).any_can_publish_assistant;
			$updatingClass = false;
			happyToast('Saved group info');
		}
	};

	const setArchiveState = async (archived: boolean) => {
		$updatingClass = true;
		const result = await api.updateClass(fetch, data.class.id, {
			archived: archived ? new Date().toISOString() : null
		});
		if (api.isErrorResponse(result)) {
			sadToast(result.detail || `Failed to ${archived ? 'archive' : 'unarchive'} group`);
		} else {
			await invalidateAll();
			archiveModal = false;
			happyToast(archived ? 'Group archived' : 'Group unarchived');
		}
		$updatingClass = false;
	};

	/**
	 * Delete the class.
	 */
	const deleteClass = async (evt: CustomEvent) => {
		evt.preventDefault();
		$loadingMessage = 'Deleting group. This may take a while.';
		$loading = true;

		if (!data.class.id) {
			$loadingMessage = '';
			$loading = false;
			sadToast(`Error: Group ID not found.`);
			return;
		}

		const result = await api.deleteClass(fetch, data.class.id);
		if (result.$status >= 300) {
			$loadingMessage = '';
			$loading = false;
			sadToast(`Error deleting group: ${JSON.stringify(result.detail, null, '  ')}`);
			return;
		}

		$loadingMessage = '';
		$loading = false;
		happyToast('Group deleted');
		await goto(resolve(`/`), { refreshAll: true });
		return;
	};

	const cloneClass = async (evt: CustomEvent<api.CopyClassRequestInfo>) => {
		evt.preventDefault();
		cloneModal = false;
		$loading = true;
		const requestInfo = evt.detail;

		if (!data.class.id) {
			$loading = false;
			sadToast(`Error: Group ID not found.`);
			return;
		}

		const copyOptions: api.CopyClassRequest = {
			name: requestInfo.groupName.toString(),
			term: requestInfo.groupSession.toString(),
			institution_id: requestInfo.institutionId ?? currentInstitutionId,
			any_can_publish_thread: requestInfo.anyCanPublishThread,
			any_can_share_assistant: requestInfo.anyCanShareAssistant,
			private: requestInfo.makePrivate,
			copy_assistants: requestInfo.assistantCopy,
			copy_users: requestInfo.userCopy,
			...parseAssistantPermissions(requestInfo.assistantPermissions)
		};

		const result = await api.copyClass(fetch, data.class.id, copyOptions);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			happyToast(
				"We've started creating your cloned group. You'll receive an email when the new group is ready.",
				5000
			);
		}
		$loading = false;
	};

	const transferClassInstitution = async () => {
		if (!hasCreatePermissionForCurrent) {
			sadToast(
				'You need permission to create classes in the current institution to transfer this group.'
			);
			return;
		}

		if (!transferInstitutionId) {
			sadToast('Select an institution to transfer this group to.');
			return;
		}

		transferring = true;
		const result = await api.transferClass(fetch, data.class.id, {
			institution_id: transferInstitutionId
		});
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			const targetInstitutionName =
				availableInstitutions.find((inst) => inst.id === transferInstitutionId)?.name ||
				response.data.institution?.name ||
				'the new institution';
			currentInstitutionId = response.data.institution_id;
			happyToast(`Group transferred to ${targetInstitutionName}.`);
			transferModal = false;
			await invalidateAll();
		}
		transferring = false;
	};

	const handleTransferInstitutionChange = (evt: Event) => {
		const target = evt.target as HTMLSelectElement;
		const selectedValue = parseInt(target.value, 10);
		transferInstitutionId = Number.isNaN(selectedValue) ? null : selectedValue;
	};

	const updatingApiKey = writable(false);
	// Handle API key update
	const submitUpdateApiKey = async (evt: SubmitEvent) => {
		evt.preventDefault();
		$updatingApiKey = true;

		const form = evt.target as HTMLFormElement;
		const formData = new FormData(form);
		const d = Object.fromEntries(formData.entries());
		const selectedDefaultKeyId = parseDefaultKeyId(selectedBillingDefaultKeyId);

		if (selectedDefaultKeyId !== null) {
			const result = api.expandResponse(
				await api.updateApiKey(
					fetch,
					data.class.id,
					undefined,
					undefined,
					undefined,
					selectedDefaultKeyId
				)
			);

			if (result.error) {
				$updatingApiKey = false;
				sadToast(result.error.detail || 'An unknown error occurred');
				return;
			}

			const response = result.data;
			apiKey = response.api_key || null;
			hasApiKey = !!response.api_key;
			apiProvider = response.api_key?.provider || apiProvider;
			$updatingApiKey = false;
			happyToast('Saved API key!');
			return;
		}

		if (!d.apiKey) {
			$updatingApiKey = false;
			sadToast('Please provide an API key.');
			return;
		}

		if (!d.endpoint && d.provider === 'azure') {
			$updatingApiKey = false;
			sadToast('Please provide your Azure deployment endpoint.');
			return;
		}

		const _apiKey = (d.apiKey as string | undefined) || '';
		const _endpoint = d.endpoint as string | undefined;
		const _provider = (d.provider as string | undefined) || 'openai';
		const result = api.expandResponse(
			await api.updateApiKey(fetch, data.class.id, _provider, _apiKey, _endpoint)
		);

		if (result.error) {
			$updatingApiKey = false;
			let msg = result.error.detail || 'An unknown error occurred';
			sadToast(msg);
		} else {
			const response = result.data;
			apiKey = response.api_key || null;
			hasApiKey = !!response.api_key;
			apiProvider = response.api_key?.provider || apiProvider;
			$updatingApiKey = false;
			happyToast('Saved API key!');
		}
	};

	const submitCreateClassCredential = async (
		evt: SubmitEvent,
		purpose: api.ClassCredentialPurpose,
		provider: api.ClassCredentialProvider
	) => {
		evt.preventDefault();
		updatingClassCredentialPurpose = purpose;

		const form = evt.target as HTMLFormElement;
		const formData = new FormData(form);
		const apiKeyValue = formData.get('apiKey')?.toString().trim() || '';
		const selectedDefaultKeyId = parseDefaultKeyId(selectedFeatureDefaultKeyIds[purpose] || '');

		if (selectedDefaultKeyId !== null) {
			try {
				const result = await api.createClassCredential(
					fetch,
					data.class.id,
					purpose,
					undefined,
					undefined,
					selectedDefaultKeyId
				);
				if (api.isErrorResponse(result)) {
					sadToast(result.detail || 'An unknown error occurred');
					return;
				}

				await invalidateAll();
				happyToast('Saved feature credential!');
			} catch {
				sadToast('An unknown error occurred');
			} finally {
				updatingClassCredentialPurpose = null;
			}
			return;
		}

		if (!apiKeyValue) {
			updatingClassCredentialPurpose = null;
			sadToast('Please provide an API key.');
			return;
		}

		try {
			const result = await api.createClassCredential(
				fetch,
				data.class.id,
				purpose,
				provider,
				apiKeyValue
			);
			if (api.isErrorResponse(result)) {
				sadToast(result.detail || 'An unknown error occurred');
				return;
			}

			await invalidateAll();
			happyToast('Saved feature credential!');
		} catch {
			sadToast('An unknown error occurred');
		} finally {
			updatingClassCredentialPurpose = null;
		}
	};

	/**
	 * Function to fetch users from the server.
	 */
	const fetchUsers = async (page: number, pageSize: number, search?: string) => {
		const limit = pageSize;
		const offset = Math.max(0, (page - 1) * pageSize);
		return api.getClassUsers(fetch, data.class.id, { limit, offset, search });
	};

	$: classId = data.class.id;
	$: canvasLinkedClass = data.class.lms_class;
	$: canvasInstances = data.canvasInstances || [];
	$: ltiLinkedClasses = data.ltiClasses || [];
	let syncingCourseBridgeRoster = false;
	let courseBridgeAccordionOpen = false;
	let canvasSyncOwnAccordionOpen = false;
	let canvasSyncOtherAccordionOpen = false;

	const syncCourseBridgeRosterFromHeader = (event: MouseEvent | TouchEvent) => {
		event.stopPropagation();
		void syncCourseBridgeRoster();
	};

	const syncCourseBridgeRoster = async () => {
		if (!ltiLinkedClasses.length) {
			sadToast('No CourseBridge courses linked to this group.');
			return;
		}
		syncingCourseBridgeRoster = true;
		const failedCourses: string[] = [];
		let syncedClasses = 0;
		try {
			for (const linkedClass of ltiLinkedClasses) {
				const result = await api.syncLTIClassRoster(fetch, data.class.id, linkedClass.id);
				const response = api.expandResponse(result);
				if (response.error) {
					const courseName = linkedClass.course_name || linkedClass.course_id || 'Unknown course';
					failedCourses.push(
						`${courseName}: ${response.error.detail || 'An unknown error occurred'}`
					);
					continue;
				}
				syncedClasses++;
			}
			invalidateAll();
			if (syncedClasses > 0) {
				timesAdded++; // Trigger a refresh of the users list in the UI
			}

			if (failedCourses.length) {
				sadToast(failedCourses[0], 6000);
				if (syncedClasses > 0) {
					happyToast(
						`Synced ${syncedClasses} CourseBridge ${syncedClasses === 1 ? 'course' : 'courses'}.`
					);
				}
				return;
			}

			happyToast(
				`Synced roster for ${syncedClasses} CourseBridge ${syncedClasses === 1 ? 'course' : 'courses'}!`
			);
		} catch {
			sadToast('Failed to sync CourseBridge roster. Please try again.');
		} finally {
			syncingCourseBridgeRoster = false;
		}
	};

	const redirectToCanvas = async (tenantId: string) => {
		const result = await api.getCanvasLink(fetch, data.class.id, tenantId);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			if (browser) {
				window.location.href = response.data.url;
				return { $status: 303, detail: 'Redirecting you to Canvas...' };
			}
		}
	};
	const dismissCanvasSync = async () => {
		const result = await api.dismissCanvasSync(fetch, data.class.id);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			invalidateAll();
		}
	};
	const enableCanvasSync = async () => {
		const result = await api.bringBackCanvasSync(fetch, data.class.id);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			invalidateAll();
		}
	};

	let disconnectCanvas = false;
	let disconnectClass = false;
	let loadedCanvasClasses = writable<CanvasClass[]>([]);
	let canvasClasses: CanvasClass[] = [];
	// The formatted canvas classes loaded from the API.
	$: canvasClasses = $loadedCanvasClasses
		.map((c) => ({
			lms_id: c.lms_id,
			name: c.name || 'Unnamed class',
			course_code: c.course_code || '',
			term: c.term,
			lms_tenant: c.lms_tenant
		}))
		.sort((a, b) => a.course_code.localeCompare(b.course_code));

	// Whether we are currently loading canvas classes from the API.
	let loadingCanvasClasses = false;
	// Load canvas classes from the API.
	const loadCanvasClasses = async () => {
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		loadingCanvasClasses = true;
		const result = await api.loadCanvasClasses(fetch, data.class.id, data.class.lms_tenant);
		const response = api.expandResponse(result);
		if (response.error) {
			loadingCanvasClasses = false;
			invalidateAll();
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			$loadedCanvasClasses = response.data.classes;
			loadingCanvasClasses = false;
		}
	};

	// State for the canvas class selection dropdown.
	let classSelectDropdownOpen = false;
	// The canvas class id
	let selectedClass = data.class.lms_class?.toString() || '';

	$: classNameDict = canvasClasses.reduce<{ [key: string]: string }>((acc, class_) => {
		acc[class_.lms_id] = `[${class_.term}] ${class_.course_code}: ${class_.name}`;
		return acc;
	}, {});
	$: selectedClassName = classNameDict[selectedClass] || 'Select a class...';

	const updateSelectedClass = async (classValue: string) => {
		canvasClassVerified = false;
		canvasClassBeingVerified = true;
		canvasClassVerificationError = '';
		classSelectDropdownOpen = false;
		selectedClass = classValue;
		await verifyCanvasClass();
	};

	const saveSelectedClass = async () => {
		if (!selectedClass) {
			return;
		}
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		const result = await api.saveCanvasClass(
			fetch,
			data.class.id,
			data.class.lms_tenant,
			selectedClass
		);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			invalidateAll();
			happyToast('Canvas class successfully linked!');
		}
	};

	let canvasClassVerified = false;
	let canvasClassBeingVerified = false;
	let canvasClassVerificationError = '';

	const verifyCanvasClass = async () => {
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		canvasClassBeingVerified = true;
		const result = await api.verifyCanvasClass(
			fetch,
			data.class.id,
			data.class.lms_tenant,
			selectedClass
		);
		const response = api.expandResponse(result);
		if (response.error) {
			canvasClassVerificationError =
				response.error.detail ||
				'There was an issue while trying to verify your access to the class roster. Try again later.';
		} else {
			canvasClassVerified = true;
		}
		canvasClassBeingVerified = false;
	};

	let syncingCanvasClass = false;
	const syncClassFromHeader = (event: MouseEvent | TouchEvent) => {
		event.stopPropagation();
		void syncClass();
	};

	const syncClass = async () => {
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		syncingCanvasClass = true;
		const result = await api.syncCanvasClass(fetch, data.class.id, data.class.lms_tenant);
		const response = api.expandResponse(result);
		if (response.error) {
			// Needed here to update the timer (Last sync: ...)
			syncingCanvasClass = false;
			invalidateAll();
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			syncingCanvasClass = false;
			invalidateAll();
			timesAdded++;
			happyToast('Synced PingPong user list with Canvas roster!');
		}
	};

	let editDropdownOpen = false;
	const deleteClassSync = async (keep: boolean) => {
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		const result = await api.deleteCanvasClassSync(
			fetch,
			data.class.id,
			data.class.lms_tenant,
			keep
		);
		const response = api.expandResponse(result);
		if (response.error) {
			editDropdownOpen = false;
			invalidateAll();
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			editDropdownOpen = false;
			$loadedCanvasClasses = [];
			selectedClass = '';
			invalidateAll();
			timesAdded++;
			happyToast('Canvas class removed successfully!');
		}
	};

	let removingCanvasConnection = false;
	const removeCanvasConnection = async (keep: boolean) => {
		if (!data.class.lms_tenant) {
			sadToast('No Canvas account linked to this group.');
			return;
		}
		removingCanvasConnection = true;
		const result = await api.removeCanvasConnection(
			fetch,
			data.class.id,
			data.class.lms_tenant,
			keep
		);
		const response = api.expandResponse(result);
		if (response.error) {
			editDropdownOpen = false;
			removingCanvasConnection = false;
			invalidateAll();
			sadToast(response.error.detail || 'An unknown error occurred', 5000);
		} else {
			editDropdownOpen = false;
			removingCanvasConnection = false;
			invalidateAll();
			timesAdded++;
			happyToast('Canvas class connection removed successfully!');
		}
	};

	let disconnectLTIModalState: Record<number, boolean> = {};
	const openDisconnectLTIModal = (ltiClassId: number) => {
		disconnectLTIModalState = { ...disconnectLTIModalState, [ltiClassId]: true };
	};

	let removingLTIConnection = false;
	const removeLTIClassLink = async (ltiClassId: number, keep: boolean) => {
		removingLTIConnection = true;
		const result = await api.removeLTIConnection(fetch, data.class.id, ltiClassId, keep);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred', 5000);
			removingLTIConnection = false;
		} else {
			invalidateAll();
			timesAdded++;
			happyToast('LTI class connection removed successfully!');
			removingLTIConnection = false;
		}
	};

	$: exportThreadsDateRangeInvalid =
		exportThreadsRange === 'filter' &&
		exportThreadsStartDate !== '' &&
		exportThreadsEndDate !== '' &&
		exportThreadsStartDate > exportThreadsEndDate;
	$: exportThreadsFilterEmpty =
		exportThreadsRange === 'filter' && !exportThreadsStartDate && !exportThreadsEndDate;
	$: exportThreadsAssistantOptions = (data.exportAssistants || [])
		.slice()
		.sort((a, b) => a.name.localeCompare(b.name));
	$: exportThreadsAssistantSelectionEmpty =
		exportThreadsAssistantScope === 'filter' && exportThreadsSelectedAssistantIds.length === 0;

	$: exportThreadsSummary =
		exportThreadsRange === 'all'
			? 'All threads'
			: exportThreadsStartDate && exportThreadsEndDate
				? `Active ${dayjs(exportThreadsStartDate).format('MMM D, YYYY')} – ${dayjs(exportThreadsEndDate).format('MMM D, YYYY')}`
				: exportThreadsStartDate
					? `Active from ${dayjs(exportThreadsStartDate).format('MMM D, YYYY')}`
					: exportThreadsEndDate
						? `Active up to ${dayjs(exportThreadsEndDate).format('MMM D, YYYY')}`
						: 'Filter by date range';

	$: exportThreadsAssistantSummary =
		exportThreadsAssistantScope === 'all'
			? 'All assistants'
			: exportThreadsSelectedAssistantIds.length === 1
				? '1 assistant'
				: `${exportThreadsSelectedAssistantIds.length} assistants`;

	const toggleExportAssistant = (assistantId: number, checked: boolean) => {
		if (checked) {
			exportThreadsSelectedAssistantIds = Array.from(
				new Set([...exportThreadsSelectedAssistantIds, assistantId])
			);
		} else {
			exportThreadsSelectedAssistantIds = exportThreadsSelectedAssistantIds.filter(
				(id) => id !== assistantId
			);
		}
	};

	const exportThreads = async () => {
		if (exportThreadsDateRangeInvalid) {
			sadToast('Start date must be before end date');
			return;
		}
		if (exportThreadsAssistantSelectionEmpty) {
			sadToast('Select at least one assistant, or pick "All assistants"');
			return;
		}

		const options: api.ExportThreadsOptions = {};
		if (exportThreadsRange === 'filter' && exportThreadsStartDate) {
			options.last_activity_after = dayjs(exportThreadsStartDate).startOf('day').toISOString();
		}
		if (exportThreadsRange === 'filter' && exportThreadsEndDate) {
			options.last_activity_before = dayjs(exportThreadsEndDate).endOf('day').toISOString();
		}
		if (exportThreadsAssistantScope === 'filter') {
			options.assistant_ids = exportThreadsSelectedAssistantIds;
		}

		const result = await api.exportThreads(fetch, data.class.id, options);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			exportThreadsModal = false;
			exportThreadsRange = 'all';
			exportThreadsStartDate = '';
			exportThreadsEndDate = '';
			exportThreadsAssistantScope = 'all';
			exportThreadsSelectedAssistantIds = [];
			happyToast("We've started exporting your threads. You'll receive an email when it's ready.");
		}
	};

	const requestSummary = async () => {
		const result = await api.requestActivitySummary(fetch, data.class.id, {
			days: daysToSummarize
		});
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			happyToast(
				"We've started creating your Activity Summary. You'll receive an email when it's ready.",
				5000
			);
		}
		daysToSummarize = defaultDaysToSummarize;
	};

	const reconnectCanvasAccount = async () => {
		if (!canvasLinkedClass) {
			sadToast('No Canvas class linked to this group.');
			return;
		}
		const tenant = canvasLinkedClass?.lms_tenant;
		const result = await api.removeCanvasConnection(fetch, data.class.id, tenant, true);
		const response = api.expandResponse(result);
		if (response.error) {
			invalidateAll();
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			await redirectToCanvas(tenant);
		}
	};

	const unsubscribeFromSummaries = async () => {
		const result = await api.unsubscribeFromSummary(fetch, data.class.id);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			happyToast(
				"Successfully unsubscribed from Activity Summaries. You won't receive any more emails."
			);
		}
	};

	const subscribeToSummaries = async () => {
		const result = await api.subscribeToSummary(fetch, data.class.id);
		const response = api.expandResponse(result);
		if (response.error) {
			sadToast(response.error.detail || 'An unknown error occurred');
		} else {
			happyToast(
				'Successfully subscribed to Activity Summaries. You will receive an email every week.'
			);
		}
	};

	const handleSubscriptionChange = async (event: Event) => {
		const target = event.target as HTMLInputElement;
		if (target.checked) {
			await subscribeToSummaries();
		} else {
			await unsubscribeFromSummaries();
		}
	};

	// The HTMLElement refs of the canvas class options.
	let classNodes: { [key: string]: HTMLElement } = {};
	// Clean up state on navigation. Invalidate data so that any changes
	// are reflected in the rest of the app. (If performance suffers here,
	// we can be more selective about what we invalidate.)
	onNavigate(({ shallow, type }) => {
		if (shallow && type === 'goto') return;

		uploads.set([]);
		trashFiles.set([]);
	});

	afterNavigate(({ shallow, type }) => {
		if (shallow && type === 'goto') return;

		invalidateAll();
	});

	$: permissions = [
		{
			name: 'View personal or published assistants',
			member: true,
			moderator: true
		},

		{
			name: 'Create a thread and view personal or published threads',
			member: true,
			moderator: true
		},
		{
			name: 'Create an assistant',
			member: !!data?.class.any_can_create_assistant || false,
			moderator: true
		},
		{
			name: 'Publish an assistant for others to chat with',
			member: !!data?.class.any_can_publish_assistant || false,
			moderator: true
		},
		{
			name: 'Create a share link for anyone, including non-PingPong users to chat with',
			member: !!data?.class.any_can_share_assistant || false,
			moderator: true
		},

		{
			name: 'Publish a thread for others to view',
			member: anyCanPublishThread,
			moderator: true
		},

		{
			name: 'View unpublished assistants created by others',
			member: false,
			moderator: !makePrivate
		},
		{
			name: 'View unpublished threads created by others (anonymized)',
			member: false,
			moderator: !makePrivate
		},
		{ name: 'Manage group information and user list', member: false, moderator: true }
	];

	let aboutToSetPrivate: boolean = false;
	let originalEvent: Event;

	function handleClick(event: MouseEvent): void {
		event.preventDefault();
		originalEvent = event;
		aboutToSetPrivate = true;
	}

	function handleMakePrivate(): void {
		if (
			!confirm(
				`You are about to make threads and assistants private in this group. This action CANNOT be undone and you'll have to create a new group to see threads and assistants of other members as a Moderator.\n\nAre you sure you want to continue?`
			)
		) {
			aboutToSetPrivate = false;
			return;
		}
		makePrivate = true;
		if (originalEvent) {
			submitParentForm(originalEvent);
		}
		aboutToSetPrivate = false;
	}
</script>

<div
	class="container flex w-full flex-col justify-between space-y-12 p-12 pt-6 [&>*+*]:border-t-3 [&>*+*]:border-blue-dark-40 dark:[&>*+*]:border-gray-700"
	bind:this={manageContainer}
>
	<div class="mb-6 flex flex-row justify-between">
		<Heading tag="h2" class="font-serif text-3xl font-medium text-blue-dark-40"
			>Manage Group</Heading
		>

		<div class="flex shrink-0 items-start gap-1">
			<Button
				pill
				size="sm"
				href="https://docs.google.com/document/d/1W6RtXiNDxlbji7BxmzMGaXT__yyITDmHzczH0d344lY/edit?usp=sharing"
				rel="noopener noreferrer"
				target="_blank"
				class="border border-blue-dark-40 bg-white text-blue-dark-40 hover:bg-blue-dark-40 hover:text-white"
			>
				<div class="flex flex-row justify-between gap-2">
					<FileLinesOutline />
					<div>User Guide</div>
				</div>
			</Button>

			<Button
				pill
				size="sm"
				class="border border-solid border-blue-dark-40 bg-white text-blue-dark-40 hover:bg-blue-dark-40 hover:text-white"
				>More options <ChevronDownOutline /></Button
			>
			<Dropdown class="overflow-y-auto">
				{#if canExportThreads}
					<DropdownItem
						ontouchstart={() => (exportThreadsModal = true)}
						onclick={() => (exportThreadsModal = true)}
						disabled={makePrivate}
						class="flex flex-row items-center gap-2 tracking-wide text-blue-dark-40 disabled:cursor-not-allowed disabled:text-gray-400 disabled:hover:bg-white"
					>
						<ShareAllOutline />
						<div>Export threads</div>
					</DropdownItem>
					{#if makePrivate}
						<Tooltip defaultClass="text-wrap py-2 px-3 text-sm font-normal shadow-xs" arrow={false}>
							You can't export threads because they are private in this group.
						</Tooltip>
					{/if}
				{/if}
				<DropdownItem
					ontouchstart={() => (cloneModal = true)}
					onclick={() => (cloneModal = true)}
					class="flex flex-row items-center gap-2 tracking-wide text-blue-dark-40"
				>
					<FileCopyOutline />
					<div>Clone group</div>
				</DropdownItem>

				{#if canEditClassInfo}
					<DropdownItem
						ontouchstart={() => (archiveModal = true)}
						onclick={() => (archiveModal = true)}
						class="flex flex-row items-center gap-2 tracking-wide text-blue-dark-40"
					>
						<ArchiveOutline />
						<div>{groupArchived ? 'Unarchive group' : 'Archive group'}</div>
					</DropdownItem>
				{/if}

				<DropdownItem
					ontouchstart={() => (deleteModal = true)}
					onclick={() => (deleteModal = true)}
					class="flex flex-row items-center gap-2 tracking-wide text-red-700"
				>
					<TrashBinOutline />
					<div>Delete group</div>
				</DropdownItem>
			</Dropdown>
			<Modal bind:open={exportThreadsModal} size="md">
				<div class="px-2 text-center">
					<EnvelopeOutline class="mx-auto mb-4 h-12 w-12 text-slate-500" />
					<h3 class="mb-1 text-xl font-bold text-gray-900 dark:text-white">Export threads</h3>
					<p class="mx-auto mb-5 w-5/6 text-sm text-gray-700 dark:text-gray-300">
						Choose which threads to export. Exporting may take a while &mdash; you'll receive an
						email when your threads are ready to download.
						{#if presignedUrlExpiration}<span class="font-bold"
								>The download link will be valid for {presignedUrlExpiration}.</span
							>{/if}
					</p>
					<div class="mb-4 px-2">
						<Accordion class="w-full text-left" flush>
							<AccordionItem paddingFlush="py-2" open>
								<span slot="header" class="mr-3 w-full">
									<div class="flex w-full flex-row items-center justify-between space-x-2">
										<div>Threads to include</div>
										<div class="text-sm font-light">{exportThreadsSummary}</div>
									</div>
								</span>
								<p class="mb-3 text-sm font-light text-gray-500">
									Pick the set of threads to include in the export. Filtering includes all threads
									that have had activity within the selected date range; all messages in matching
									threads are exported.
								</p>
								<Radio name="exportThreadsRange" value="all" bind:group={exportThreadsRange}>
									All threads
								</Radio>
								<Radio name="exportThreadsRange" value="filter" bind:group={exportThreadsRange}>
									Filter by date range
								</Radio>
								{#if exportThreadsRange === 'filter'}
									<div
										class="mt-3 ml-7 rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-gray-700 dark:bg-gray-800"
									>
										<div class="grid gap-3 sm:grid-cols-2">
											<div>
												<Label for="exportThreadsStartDate" class="mb-1 text-xs font-medium">
													Active from
												</Label>
												<Input
													id="exportThreadsStartDate"
													type="date"
													max={exportThreadsEndDate || undefined}
													bind:value={exportThreadsStartDate}
												/>
											</div>
											<div>
												<Label for="exportThreadsEndDate" class="mb-1 text-xs font-medium">
													Active until
												</Label>
												<Input
													id="exportThreadsEndDate"
													type="date"
													min={exportThreadsStartDate || undefined}
													bind:value={exportThreadsEndDate}
												/>
											</div>
										</div>
										{#if exportThreadsDateRangeInvalid}
											<Helper class="mt-2" color="red">
												"Active from" must be before "Active until".
											</Helper>
										{:else if exportThreadsFilterEmpty}
											<Helper class="mt-2" color="red">
												Set at least one date, or pick "All threads" above.
											</Helper>
										{:else}
											<Helper class="mt-2">
												Leave either field blank to leave that end of the window open.
											</Helper>
										{/if}
									</div>
								{/if}
							</AccordionItem>
							<AccordionItem paddingFlush="py-2">
								<span slot="header" class="mr-3 w-full">
									<div class="flex w-full flex-row items-center justify-between space-x-2">
										<div>Assistants to include</div>
										<div class="text-sm font-light">{exportThreadsAssistantSummary}</div>
									</div>
								</span>
								<Radio
									name="exportThreadsAssistantScope"
									value="all"
									bind:group={exportThreadsAssistantScope}
								>
									All assistants
								</Radio>
								<Radio
									name="exportThreadsAssistantScope"
									value="filter"
									bind:group={exportThreadsAssistantScope}
									disabled={exportThreadsAssistantOptions.length === 0}
								>
									Selected assistants
								</Radio>
								{#if exportThreadsAssistantScope === 'filter'}
									<div
										class="mt-3 ml-7 max-h-56 overflow-y-auto rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-gray-700 dark:bg-gray-800"
									>
										<div class="mb-3 flex justify-end gap-2">
											<Button
												pill
												size="xs"
												color="alternative"
												onclick={() =>
													(exportThreadsSelectedAssistantIds = exportThreadsAssistantOptions.map(
														(assistant) => assistant.id
													))}>Select all</Button
											>

											<Button
												pill
												size="xs"
												color="alternative"
												onclick={() => (exportThreadsSelectedAssistantIds = [])}>Clear</Button
											>
										</div>
										<div class="space-y-2">
											{#each exportThreadsAssistantOptions as assistant (assistant.id)}
												<Checkbox
													id={`exportAssistant${assistant.id}`}
													color="blue"
													checked={exportThreadsSelectedAssistantIds.includes(assistant.id)}
													onchange={(event) =>
														toggleExportAssistant(assistant.id, event.currentTarget.checked)}
												>
													<span class="break-words">{assistant.name}</span>
												</Checkbox>
											{/each}
										</div>
										{#if exportThreadsAssistantSelectionEmpty}
											<Helper class="mt-2" color="red">
												Select at least one assistant, or pick "All assistants" above.
											</Helper>
										{/if}
									</div>
								{:else if exportThreadsAssistantOptions.length === 0}
									<Helper class="mt-2">No assistants are available to filter by.</Helper>
								{/if}
							</AccordionItem>
						</Accordion>
					</div>
					<div class="flex justify-center gap-4">
						<Button pill color="alternative" onclick={() => (exportThreadsModal = false)}
							>Cancel</Button
						>

						<Button
							pill
							outline
							color="blue"
							onclick={exportThreads}
							disabled={exportThreadsDateRangeInvalid ||
								exportThreadsFilterEmpty ||
								exportThreadsAssistantSelectionEmpty}>Export threads</Button
						>
					</div>
				</div>
			</Modal>
			<Modal bind:open={deleteModal} size="xs" autoclose>
				<ConfirmationModal
					warningTitle={`Delete ${data?.class.name || 'this group'}?`}
					warningDescription="All assistants, threads and files associated with this group will be deleted."
					warningMessage="This action cannot be undone."
					cancelButtonText="Cancel"
					confirmText="delete"
					confirmButtonText="Delete group"
					on:confirm={deleteClass}
					on:cancel={() => (deleteModal = false)}
				/>
			</Modal>
			<Modal bind:open={archiveModal} size="xs" autoclose={!groupArchived}>
				{#if groupArchived}
					<div class="px-2 text-center">
						<ArchiveOutline class="mx-auto mb-4 h-12 w-12 text-slate-500" />
						<h3 class="mb-4 text-xl font-bold text-gray-900">Unarchive this group?</h3>
						<p class="mb-6 text-sm text-gray-700">
							Members will be able to create threads, continue conversations, upload content, and
							edit assistants again.
						</p>
						<div class="flex justify-center gap-3">
							<Button pill color="alternative" onclick={() => (archiveModal = false)}>Cancel</Button
							>

							<Button pill color="blue" onclick={() => setArchiveState(false)}
								>Unarchive group</Button
							>
						</div>
					</div>
				{:else}
					<ConfirmationModal
						warningTitle={`Archive ${data?.class.name || 'this group'}?`}
						warningDescription="Members can still view threads, messages, and assistants, but no one can create new content or edit assistants until the group is unarchived."
						warningMessage="Membership, settings, cloning, copying assistants out, exports, and cleanup actions will remain available."
						cancelButtonText="Cancel"
						confirmText="archive"
						confirmButtonText="Archive group"
						on:confirm={() => setArchiveState(true)}
						on:cancel={() => (archiveModal = false)}
					/>
				{/if}
			</Modal>
			<Modal bind:open={cloneModal} size="md">
				<CloneClassModal
					groupName={data?.class.name || ''}
					groupSession={data?.class.term || ''}
					institutions={availableInstitutions}
					{currentInstitutionId}
					{makePrivate}
					aiProvider={apiProvider}
					{anyCanPublishThread}
					{assistantPermissions}
					{anyCanShareAssistant}
					on:confirm={cloneClass}
					on:cancel={() => (cloneModal = false)}
				/>
			</Modal>
			<Modal bind:open={transferModal} size="md">
				<div class="flex flex-col gap-4 p-1">
					<Heading customSize="text-xl" tag="h3"
						><Secondary class="font-serif text-3xl font-medium text-blue-dark-40"
							>Transfer group</Secondary
						></Heading
					>
					<p class="text-sm text-slate-700">
						Move this group to another institution without losing your roster or settings. You can
						only transfer this group to an institution where you have create-group permissions.
					</p>
					<div class="rounded-xl border border-slate-200 bg-slate-50 p-4">
						<div class="text-xs tracking-wide text-slate-500 uppercase">Current institution</div>
						<div class="text-base font-semibold text-slate-900">
							{data.class.institution?.name || 'Not linked to an institution'}
						</div>
					</div>
					<div class="space-y-2">
						<Label for="transferInstitution">Transfer to</Label>
						{#if transferInstitutionOptions.length > 0}
							<Select
								id="transferInstitution"
								name="transferInstitution"
								items={transferInstitutionOptions}
								value={transferInstitutionId ? transferInstitutionId.toString() : ''}
								onchange={handleTransferInstitutionChange}
								disabled={transferring}
							/>
						{:else}
							<div class="rounded-lg border border-slate-200 bg-white p-3 text-sm text-slate-700">
								No other eligible institutions available for transfer.
							</div>
						{/if}
					</div>
					<div class="flex flex-row justify-end gap-2">
						<Button
							pill
							color="light"
							onclick={() => (transferModal = false)}
							disabled={transferring}>Cancel</Button
						>
						<Button
							type="button"
							pill
							color="blue"
							class="flex items-center gap-2"
							disabled={transferring || !transferInstitutionId || !hasCreatePermissionForCurrent}
							onclick={transferClassInstitution}
						>
							{#if transferring}
								<Spinner size="5" />
								<span>Transferring...</span>
							{:else}
								<span class="flex items-center gap-2">
									Transfer<ArrowRightOutline class="h-4 w-4" />
								</span>
							{/if}
						</Button>
					</div>
				</div>
			</Modal>
		</div>
	</div>
	{#if canEditClassInfo}
		<form onsubmit={updateClass} class="pt-4">
			<div class="grid gap-x-6 gap-y-8 md:grid-cols-3">
				<div>
					<Heading customSize="text-xl" tag="h3"
						><Secondary class="text-3xl font-normal text-black">Group Details</Secondary></Heading
					>
					<Info>General information about the group.</Info>
				</div>
				<div>
					<Label for="name">Name</Label>
					<Input
						id="name"
						name="name"
						value={data.class.name}
						onchange={submitParentForm}
						disabled={$updatingClass}
					/>
				</div>

				<div>
					<Label for="term">Session</Label>
					<Input
						id="term"
						name="term"
						value={data.class.term}
						onchange={submitParentForm}
						disabled={$updatingClass}
					/>
				</div>
				<div></div>
				<div>
					<Label class="mb-1">Institution</Label>
					<p class="text-sm">{data.class.institution?.name || 'Not linked to an institution'}</p>
				</div>

				<div class="flex items-end">
					{#if availableTransferInstitutions.length > 0}
						<Button
							type="button"
							pill
							color="light"
							class="flex items-center gap-2 px-3 py-1.5 text-xs"
							onclick={() => (transferModal = true)}
						>
							Transfer to another institution
							<ArrowRightOutline class="h-4 w-4" />
						</Button>
					{/if}
				</div>

				{#if !makePrivate}
					<div></div>
					<Helper
						>Choose whether to make threads and assistants in this group private. When checked,
						unpublished threads and assistants can only be viewed by those who created them.</Helper
					>
					<div>
						<Checkbox
							id="make_private"
							name="make_private"
							disabled={$updatingClass || makePrivate}
							onclick={handleClick}
							bind:checked={makePrivate}
						>
							Make threads and assistants private
						</Checkbox>
						<Modal bind:open={aboutToSetPrivate} size="sm" autoclose>
							<ConfirmationModal
								warningTitle="Are you sure you want to make threads and assistants private?"
								warningDescription="If you turn this setting on, only members can view unpublished threads and assistants they create."
								warningMessage="This action cannot be undone."
								cancelButtonText="Cancel"
								confirmText="confirm"
								confirmButtonText="Make private"
								on:confirm={handleMakePrivate}
								on:cancel={() => (aboutToSetPrivate = false)}
							/>
						</Modal>
					</div>
				{/if}

				<div></div>
				<Helper
					>Choose whether to allow members to share their threads with the rest of the group.
					Moderators are always allowed to publish threads.</Helper
				>
				<div>
					<Checkbox
						id="any_can_publish_thread"
						name="any_can_publish_thread"
						disabled={$updatingClass}
						onchange={submitParentForm}
						bind:checked={anyCanPublishThread}>Allow members to publish threads</Checkbox
					>
				</div>

				<div></div>
				<Helper
					>Choose the level of permissions members should have for creating their own assistants and
					sharing them with the group. Moderators will always be able to create and publish
					assistants.</Helper
				>
				<Select
					items={asstPermOptions}
					value={assistantPermissions}
					name="asst_perm"
					onchange={submitParentForm}
					disabled={$updatingClass}
				/>

				<div></div>
				<Helper
					>Choose whether to allow members to create shared links, allowing anyone, even without a
					PingPong account to interact with a published assistant. Moderators will always be able to
					create Shared Links for published assistants.</Helper
				>
				<Checkbox
					id="any_can_share_assistant"
					name="any_can_share_assistant"
					disabled={$updatingClass || !anyCanPublishAssistant}
					onchange={submitParentForm}
					bind:checked={anyCanShareAssistant}
					class={$updatingClass || !anyCanPublishAssistant
						? 'text-gray-400'
						: '!text-gray-900 !opacity-100'}
				>
					Allow members to create public share links for assistants
				</Checkbox>
				<div></div>

				<div class="col-span-2 flex flex-col gap-3">
					{#if makePrivate}
						<div
							class="border-gradient-to-r col-span-2 flex items-center rounded-lg bg-gradient-to-r from-gray-800 to-gray-600 px-4 py-3 text-sm text-white"
						>
							<LockSolid class="mr-3 h-8 w-8" />
							<span>
								Unpublished threads and assistants are private in your group. <span
									class="font-semibold">This setting cannot be changed.</span
								>
							</span>
						</div>
					{/if}
					{#if groupArchived}
						<div
							class="col-span-2 flex items-center justify-between gap-3 rounded-lg bg-slate-800 px-4 py-3 text-sm text-white"
						>
							<div class="flex items-center">
								<ArchiveOutline class="mr-3 h-8 w-8 shrink-0" />
								<span>
									This group is archived. Members can view existing content, but new content and
									assistant edits are frozen.
								</span>
							</div>
							{#if canEditClassInfo}
								<Button
									pill
									size="xs"
									color="light"
									class="shrink-0"
									onclick={() => setArchiveState(false)}>Unarchive</Button
								>
							{/if}
						</div>
					{/if}
					<PermissionsTable {permissions} />
				</div>
			</div>
		</form>
	{/if}

	{#if subscriptionInfo && hasApiKey}
		<div bind:this={summaryElement} class="grid gap-x-6 gap-y-8 pt-6 md:grid-cols-3">
			<div>
				<Heading customSize="text-xl font-bold" tag="h3"
					><Secondary class="text-3xl font-normal text-black">Activity Summaries</Secondary
					></Heading
				>
				<div class="flex flex-col gap-2">
					<Info>Manage your subscription to this group's Activity Summaries.</Info>
					<a
						href={resolve('profile')}
						class="hover:text-blue-dark-100 flex max-w-max shrink-0 flex-row items-center justify-center gap-1 rounded-full border border-gray-400 bg-white p-1 px-3 text-xs font-light text-gray-600 transition-all hover:border-blue-dark-40 hover:bg-blue-dark-40 hover:text-white"
					>
						Manage All Subscriptions
						<ArrowRightOutline size="md" class="inline-block" />
					</a>
				</div>
			</div>
			<div class="col-span-2 flex flex-col gap-5">
				{#if makePrivate}
					<div
						class="border-gradient-to-r col-span-2 flex items-center rounded-lg bg-gradient-to-r from-gray-800 to-gray-600 px-4 py-2 text-sm text-white"
					>
						<EyeSlashOutline class="mr-3 h-8 w-8" strokeWidth="1" />
						<span> Activity Summaries are unavailable for private groups. </span>
					</div>
				{/if}
				<div class="flex flex-col gap-2">
					<div class="flex flex-row flex-wrap items-end justify-between gap-y-2">
						<div class="flex shrink-0 flex-row items-center gap-2">
							<DropdownBadge
								extraClasses={makePrivate
									? 'border-gray-400 from-gray-50 to-gray-100 text-gray-400 items-center'
									: 'border-blue-400 from-blue-50 to-blue-100 text-blue-700 items-center'}
							>
								<span slot="name">New</span>
							</DropdownBadge>
							<Label for="subscribe" color={makePrivate ? 'disabled' : 'gray'}>
								Sign up for Activity Summaries
							</Label>
						</div>
						{#if !makePrivate}
							<Button
								pill
								size="sm"
								class="hover:text-blue-dark-100 flex max-w-max shrink-0 flex-row items-center justify-center gap-1.5 rounded-full border border-blue-dark-40 bg-white p-1 px-3 text-xs text-blue-dark-40 transition-all hover:bg-blue-dark-40 hover:text-white"
								ontouchstart={() => (customSummaryModal = true)}
								onclick={() => (customSummaryModal = true)}
							>
								<RectangleListOutline />
								<div>Request an Activity Summary</div>
							</Button>
						{/if}
						<Modal bind:open={customSummaryModal} size="xs" autoclose>
							<div class="flex flex-col items-center gap-4 px-2 text-center">
								<EnvelopeOpenSolid class="mx-auto h-12 w-12 text-slate-500" />
								<h3 class="text-xl font-bold text-gray-900 dark:text-white">
									Let's set up your Activity Summary
								</h3>
								<p class="text-sm text-gray-700 dark:text-gray-300">
									Select the number of days you'd like to summarize. Depending on the number of
									threads in your group, creating an Activity Summary may take a while. You'll
									receive an email with your Activity Summary.
								</p>
								<div class="flex w-full flex-col items-center gap-1">
									<Label for="days">Number of days to summarize</Label>
									<Input
										type="number"
										id="days"
										bind:value={daysToSummarize}
										name="days"
										placeholder="7"
										class="w-1/3"
									/>
								</div>
								<div class="flex justify-center gap-4">
									<Button pill color="alternative" onclick={() => (customSummaryModal = false)}
										>Cancel</Button
									>

									<Button pill outline color="blue" onclick={requestSummary}>Request Summary</Button
									>
								</div>
							</div>
						</Modal>
					</div>
					<Helper color={makePrivate ? 'disabled' : 'gray'}
						>PingPong will gather all thread activity in your group and send an AI-generated summary
						with relevant thread links to all Moderators at the end of each week. You can change
						your selection at any time.
					</Helper>
					<Checkbox
						id="subscribe"
						color="blue"
						class={makePrivate ? 'text-gray-400' : ''}
						checked={data.subscription?.subscribed && !makePrivate}
						disabled={makePrivate}
						onchange={handleSubscriptionChange}>Send me weekly Activity Summaries</Checkbox
					>
				</div>
			</div>
		</div>
	{/if}
	{#if canViewApiKey || canEditClassInfo || lastRateLimitedAt}
		<div class="grid gap-x-6 gap-y-8 pt-6 md:grid-cols-3">
			<div>
				{#if canViewApiKey}
					<Heading customSize="text-xl font-bold" tag="h3"
						><Secondary class="text-3xl font-normal text-black">Billing</Secondary></Heading
					>
					<Info>Information about your group's credentials.</Info>
				{:else}
					<Heading customSize="text-xl font-bold" tag="h3"
						><Secondary class="text-3xl font-normal text-black">AI Provider</Secondary></Heading
					>
					<Info>Your AI Provider powers Chat and Voice mode interactions in your group.</Info>
				{/if}
			</div>
			{#if canViewApiKey}
				<div class="col-span-2">
					{#if !hasApiKey}
						<form onsubmit={submitUpdateApiKey}>
							<div class="flex flex-row items-center justify-between">
								<Label for="provider">Choose your AI provider:</Label>
								{#if hasBillingDefaultKeys}
									<button
										type="button"
										id="billing-default-key-btn"
										class="cursor-pointer text-xs font-medium underline select-none"
									>
										Use pre-configured...
									</button>
									<Dropdown
										triggeredBy="#billing-default-key-btn"
										bind:open={billingDefaultKeyDropdownOpen}
										class="w-80"
									>
										{#if billingDefaultKeys.institution.length > 0}
											<div
												class="px-3 py-1.5 text-xs font-semibold tracking-wide text-gray-500 uppercase"
											>
												Institution
											</div>
											{#each billingDefaultKeys.institution as key (key.id)}
												<DropdownItem
													class="flex items-center gap-2 text-sm"
													onclick={() => selectBillingDefaultKey(String(key.id))}
												>
													{#if key.provider === 'openai'}
														<OpenAILogo size="4" extraClass="shrink-0" />
													{:else if key.provider === 'azure'}
														<AzureLogo size="4" />
													{/if}
													{formatDefaultKeyLabel(key)}
												</DropdownItem>
											{/each}
										{/if}
										{#if billingDefaultKeys.general.length > 0}
											{#if billingDefaultKeys.institution.length > 0}
												<DropdownDivider />
											{/if}
											<div
												class="px-3 py-1.5 text-xs font-semibold tracking-wide text-gray-500 uppercase"
											>
												General
											</div>
											{#each billingDefaultKeys.general as key (key.id)}
												<DropdownItem
													class="flex items-center gap-2 text-sm"
													onclick={() => selectBillingDefaultKey(String(key.id))}
												>
													{#if key.provider === 'openai'}
														<OpenAILogo size="4" extraClass="shrink-0" />
													{:else if key.provider === 'azure'}
														<AzureLogo size="4" />
													{/if}
													{formatDefaultKeyLabel(key)}
												</DropdownItem>
											{/each}
										{/if}
									</Dropdown>
								{/if}
							</div>

							<Helper class="mb-3">
								Choose the AI provider you'd like to use for your group. You'll need an API key and
								potentially additional details to set up the connection.

								<b>You can't change your selection later.</b>
							</Helper>

							<div class="mb-5 grid w-full gap-4 md:grid-cols-2 xl:w-2/3">
								<Radio
									name="provider"
									value="openai"
									bind:group={apiProvider}
									disabled={!!selectedBillingDefaultKey}
									custom
									class="hidden-radio"
								>
									<div
										class="inline-flex w-full min-w-fit items-center gap-4 rounded-lg border border-gray-200 bg-white px-5 py-3 font-normal text-gray-900 peer-checked:border-red-600 peer-checked:font-medium peer-checked:text-red-600 {selectedBillingDefaultKey
											? 'cursor-not-allowed opacity-60'
											: 'cursor-pointer hover:bg-gray-100 hover:text-gray-600'} dark:bg-gray-800 dark:text-gray-400 dark:hover:bg-gray-700"
									>
										<OpenAILogo size="8" extraClass="shrink-0" />
										<div class="w-full text-base">OpenAI</div>
										{#if selectedBillingDefaultKey?.provider === 'openai'}
											<LockSolid class="h-4 w-4 shrink-0 text-gray-400" />
										{/if}
									</div>
								</Radio>
								<Radio
									name="provider"
									value="azure"
									bind:group={apiProvider}
									disabled={!!selectedBillingDefaultKey}
									custom
									class="hidden-radio"
								>
									<div
										class="inline-flex w-full items-center gap-4 rounded-lg border border-gray-200 bg-white px-5 py-3 font-normal text-gray-900 peer-checked:border-red-600 peer-checked:font-medium peer-checked:text-red-600 {selectedBillingDefaultKey
											? 'cursor-not-allowed opacity-60'
											: 'cursor-pointer hover:bg-gray-100 hover:text-gray-600'} dark:bg-gray-800 dark:text-gray-400 dark:hover:bg-gray-700"
									>
										<AzureLogo size="8" />
										<div class="w-full text-base">Azure</div>
										{#if selectedBillingDefaultKey?.provider === 'azure'}
											<LockSolid class="h-4 w-4 shrink-0 text-gray-400" />
										{/if}
									</div>
								</Radio>
							</div>
							{#if selectedBillingDefaultKey}
								{#if selectedBillingDefaultKey.endpoint}
									<Label for="endpoint" class="text-sm text-gray-500">Deployment Endpoint</Label>
									<div class="relative mb-4 w-full text-sm text-gray-700">
										{selectedBillingDefaultKey.endpoint}
									</div>
								{/if}
								<Label for="apiKey">API Key</Label>
								<div class="relative w-full pt-2 pb-2">
									<ButtonGroup class="w-full">
										<InputAddon>
											<LockSolid class="h-5 w-5 text-gray-400" />
										</InputAddon>
										<Input
											id="apiKey"
											name="apiKey"
											disabled
											value={formatDefaultKeyLabel(selectedBillingDefaultKey)}
											defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right font-mono bg-gray-50"
										/>
										<Button
											outline
											color="none"
											class="rounded-l-none border border-gray-300 bg-white px-3 text-gray-600 hover:bg-red-50 hover:text-red-500"
											on:click={clearBillingDefaultKey}
										>
											<CloseOutline class="h-4 w-4" />
										</Button>
									</ButtonGroup>
								</div>
							{:else}
								{#if apiProvider == 'azure'}
									<Label for="endpoint">Deployment Endpoint</Label>
									<div class="relative mb-4 w-full pt-2 pb-2">
										<ButtonGroup class="w-full">
											<InputAddon>
												<GlobeOutline class="h-6 w-6" />
											</InputAddon>
											<Input
												id="endpoint"
												name="endpoint"
												autocomplete="off"
												placeholder="Your deployment endpoint here"
												defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right"
											/>
										</ButtonGroup>
									</div>
								{/if}
								<Label for="apiKey">API Key</Label>
								<div class="relative w-full pt-2 pb-2">
									<ButtonGroup class="w-full">
										<InputAddon>
											<PenOutline class="h-6 w-6" />
										</InputAddon>
										<Input
											id="apiKey"
											name="apiKey"
											autocomplete="off"
											placeholder="Your API key here"
											defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right font-mono"
										/>
									</ButtonGroup>
								</div>
							{/if}
							<div class="flex flex-row justify-center">
								<Button
									pill
									type="submit"
									disabled={$updatingApiKey}
									class="mt-5 bg-orange text-white hover:bg-orange-dark">Save</Button
								>
							</div>
						</form>
					{:else}
						<Label for="provider" class="mb-1 text-sm">Provider</Label>
						<div class="mb-5 flex flex-row items-center gap-1.5" id="provider">
							{#if apiKey?.provider == 'openai'}
								<OpenAILogo size="5" />
								<span class="text-sm font-normal">OpenAI</span>
							{:else if apiKey?.provider == 'azure'}
								<AzureLogo size="5" />
								<span class="text-sm font-normal">Azure</span>
							{:else if apiKey?.provider}
								<span class="text-sm font-normal">{apiKey?.provider}</span>
							{:else}
								<span class="text-sm font-normal">Unknown</span>
							{/if}
						</div>
						{#if apiKey?.provider == 'azure'}
							<Label for="deploymentEndpoint" class="text-sm">Deployment Endpoint</Label>
							<div class="relative mb-4 w-full">
								<span id="deploymentEndpoint" class="font-mono text-sm font-normal"
									>{apiKey?.endpoint || 'Unknown endpoint'}</span
								>
							</div>
						{/if}
						<Label for="apiKey" class="text-sm">API Key</Label>
						<div class="relative mb-1 w-full">
							<span id="apiKey" class="font-mono text-sm font-normal"
								>{apiKey?.redacted_api_key}</span
							>
						</div>
						{#if apiKey?.provider == 'openai'}
							<Helper
								>All your group's assistants, threads, and associated files are tied to your group's
								OpenAI API key, so it can't be changed.</Helper
							>
						{:else if apiKey?.provider == 'azure'}
							<Helper>Changing your Azure API key is not currently supported.</Helper>
						{:else}
							<Helper>Your group's API key can't be changed</Helper>
						{/if}
					{/if}
				</div>
			{:else if canEditClassInfo}
				<div class="col-span-2">
					{#if configuredAiProvider}
						<Label for="provider" class="mb-1 text-sm">Provider</Label>
						<div class="mb-5 flex flex-row items-center gap-1.5" id="provider">
							{#if configuredAiProvider === 'openai'}
								<OpenAILogo size="5" />
								<span class="text-sm font-normal">OpenAI</span>
							{:else if configuredAiProvider === 'azure'}
								<AzureLogo size="5" />
								<span class="text-sm font-normal">Azure</span>
							{:else}
								<span class="text-sm font-normal">{configuredAiProvider}</span>
							{/if}
						</div>
						<div class="mb-1 flex flex-row items-center gap-4" id="apiKeyStatus">
							<Label class="text-sm">API Key</Label>
							{#if hasApiKey}
								<div class="flex items-center gap-1">
									<CheckCircleOutline class="h-4 w-4 text-green-600" />
									<span class="text-sm font-normal text-green-600">Configured</span>
								</div>
							{:else}
								<div class="flex items-center gap-1">
									<ExclamationCircleOutline class="h-4 w-4 text-amber-600" />
									<span class="text-sm font-normal text-amber-600">Not configured</span>
								</div>
							{/if}
						</div>
						{#if !hasApiKey}
							<Helper>Contact a group admin to set the API key.</Helper>
						{/if}
					{:else}
						<Label class="mb-1 text-sm">Provider</Label>
						{#if hasApiKeyReadError}
							<div class="mb-1 flex flex-row items-center gap-1">
								<ExclamationCircleOutline class="h-4 w-4 text-red-600" />
								<span class="text-sm font-normal text-red-600">Unknown</span>
							</div>
							<Helper>Unable to load the AI provider status right now.</Helper>
						{:else}
							<div class="mb-1 flex flex-row items-center gap-1">
								<ExclamationCircleOutline class="h-4 w-4 text-amber-600" />
								<span class="text-sm font-normal text-amber-600">Not configured</span>
							</div>
							<Helper
								>Contact a group admin to configure your AI Provider and start using PingPong.</Helper
							>
						{/if}
					{/if}
				</div>
			{/if}

			{#if lastRateLimitedAt}
				{#if canViewApiKey}
					<div></div>
				{/if}
				<div class="col-span-2">
					<Alert color="red" defaultClass="p-4 gap-3 text-sm border-2">
						<div class="p-1.5">
							<div class="flex items-center gap-3">
								<ExclamationCircleOutline class="h-6 w-6" />
								<span class="text-lg font-medium"
									>Important: Your group has reached OpenAI's request limit</span
								>
							</div>
							<p class="mt-2 mb-4 text-base">
								Your group has recently made more requests to OpenAI than allowed, which means
								you've hit the maximum request limit for now. While you can continue using this
								group, you might have trouble starting new threads or continuing existing
								conversations.
							</p>
							<p class="mt-2 mb-4 text-sm">
								The last time this limit was reached was on <span class="font-medium"
									>{lastRateLimitedAt}</span
								>. This warning will disappear after 7 days.
							</p>
							<p class="mt-2 text-sm">
								To fix this, try making fewer requests, or if you need more, talk to your group
								administrator about increasing your limit.
							</p>
						</div>
					</Alert>
				</div>
			{/if}
		</div>
	{/if}
	{#if canViewApiKey || (canEditClassInfo && (hasGeminiCredential || hasElevenlabsCredential))}
		<div class="grid gap-x-6 gap-y-8 pt-6 md:grid-cols-3">
			<div>
				<Heading customSize="text-xl font-bold" tag="h3"
					><Secondary class="text-3xl font-normal text-black">Additional Providers</Secondary
					></Heading
				>
				{#if canViewApiKey}
					<Info>Some PingPong features may require billing details from additional providers.</Info>
				{:else}
					<Info
						>Some PingPong features may utilize additional providers for specialized capabilities.</Info
					>
				{/if}
			</div>
			<div class="col-span-2">
				<div class="mb-4 flex items-center justify-between">
					<div class="text-lg font-medium text-gray-900">Lecture Videos</div>
					{#if canViewApiKey && !classCredentialsLoaded}
						<div class="flex items-center gap-1.5 text-sm font-medium text-red-600">
							<ExclamationCircleOutline class="h-4 w-4" />
							<span>Credential status unavailable</span>
						</div>
					{:else if allFeatureCredentialsConfigured && hasApiKey}
						<div class="flex items-center gap-1.5 text-sm font-medium text-green-600">
							<CheckCircleOutline class="h-4 w-4" />
							<span>Ready to use</span>
						</div>
					{:else if allFeatureCredentialsConfigured}
						<div class="flex items-center gap-1.5 text-sm font-medium text-amber-600">
							<ExclamationCircleOutline class="h-4 w-4" />
							<span>Additional providers configured, but AI provider key missing</span>
						</div>
					{:else}
						<div class="flex items-center gap-1.5 text-sm font-medium text-amber-600">
							<ExclamationCircleOutline class="h-4 w-4" />
							<span>Needs setup before use</span>
						</div>
					{/if}
				</div>
				{#if canViewApiKey && !classCredentialsLoaded}
					<Alert color="red">
						<span class="font-medium">Unable to load saved provider credentials.</span>
						Refresh the page and try again.
					</Alert>
				{:else if canViewApiKey}
					{#each visibleFeatureCredentialConfigs as featureCredential, i (featureCredential.purpose)}
						{@const slot = classCredentials.find(
							(c) => c.purpose === featureCredential.purpose
						) || {
							purpose: featureCredential.purpose,
							credential: null
						}}
						{#if i > 0}
							<hr class="my-5 border-gray-200" />
						{/if}
						{#if !slot.credential}
							{@const groupedDefaultKeys =
								featureCredential.provider === 'elevenlabs'
									? narrationDefaultKeys
									: manifestDefaultKeys}
							{@const hasFeatureDefaultKeys =
								groupedDefaultKeys.institution.length > 0 || groupedDefaultKeys.general.length > 0}
							{@const selectedDefaultKey = getSelectedDefaultKey(
								selectedFeatureDefaultKeyIds[featureCredential.purpose] || ''
							)}
							<form
								onsubmit={(event) =>
									submitCreateClassCredential(
										event,
										featureCredential.purpose,
										featureCredential.provider
									)}
							>
								<div class="flex flex-row items-center justify-between">
									<Label for={`feature-api-key-${featureCredential.purpose}`} class="text-sm">
										{featureCredential.providerLabel}: {featureCredential.title}
									</Label>

									{#if hasFeatureDefaultKeys}
										<button
											type="button"
											id={`feature-default-key-btn-${featureCredential.purpose}`}
											class="cursor-pointer text-xs font-medium underline select-none"
										>
											Use pre-configured...
										</button>
										<Dropdown
											triggeredBy={`#feature-default-key-btn-${featureCredential.purpose}`}
											bind:open={featureDefaultKeyDropdownOpen[featureCredential.purpose]}
											class="w-80"
										>
											{#if groupedDefaultKeys.institution.length > 0}
												<div
													class="px-3 py-1.5 text-xs font-semibold tracking-wide text-gray-500 uppercase"
												>
													Institution
												</div>
												{#each groupedDefaultKeys.institution as key (key.id)}
													<DropdownItem
														class="flex items-center gap-2 text-sm"
														onclick={() =>
															selectFeatureDefaultKey(featureCredential.purpose, String(key.id))}
													>
														{#if key.provider === 'elevenlabs'}
															<ElevenLabsLogo size="4" />
														{:else if key.provider === 'gemini'}
															<GeminiLogo size="4" />
														{/if}
														{formatDefaultKeyLabel(key)}
													</DropdownItem>
												{/each}
											{/if}
											{#if groupedDefaultKeys.general.length > 0}
												{#if groupedDefaultKeys.institution.length > 0}
													<DropdownDivider />
												{/if}
												<div
													class="px-3 py-1.5 text-xs font-semibold tracking-wide text-gray-500 uppercase"
												>
													General
												</div>
												{#each groupedDefaultKeys.general as key (key.id)}
													<DropdownItem
														class="flex items-center gap-2 text-sm"
														onclick={() =>
															selectFeatureDefaultKey(featureCredential.purpose, String(key.id))}
													>
														{#if key.provider === 'elevenlabs'}
															<ElevenLabsLogo size="4" />
														{:else if key.provider === 'gemini'}
															<GeminiLogo size="4" />
														{/if}
														{formatDefaultKeyLabel(key)}
													</DropdownItem>
												{/each}
											{/if}
										</Dropdown>
									{/if}
								</div>
								<Helper class="mb-3"
									>{featureCredential.description}
									<b>You can't change the API key later.</b></Helper
								>
								{#if selectedDefaultKey}
									<Label for={`feature-api-key-${featureCredential.purpose}`} class="text-sm"
										>API Key</Label
									>
									<div class="relative w-full pt-2 pb-2">
										<ButtonGroup class="w-full">
											<InputAddon>
												<LockSolid class="h-5 w-5 text-gray-400" />
											</InputAddon>
											<Input
												id={`feature-api-key-${featureCredential.purpose}`}
												name="apiKey"
												disabled
												value={selectedDefaultKey ? formatDefaultKeyLabel(selectedDefaultKey) : ''}
												defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right font-mono bg-gray-50"
											/>
											<Button
												outline
												color="none"
												class="rounded-l-none border border-gray-300 bg-white px-3 text-gray-600 hover:bg-red-50 hover:text-red-500"
												on:click={() => clearFeatureDefaultKey(featureCredential.purpose)}
											>
												<CloseOutline class="h-4 w-4" />
											</Button>
										</ButtonGroup>
									</div>
									<div class="flex justify-end">
										<Button
											type="submit"
											disabled={updatingClassCredentialPurpose !== null}
											class="bg-orange text-white hover:bg-orange-dark"
										>
											{updatingClassCredentialPurpose === featureCredential.purpose
												? 'Saving...'
												: 'Save'}
										</Button>
									</div>
								{:else}
									<div class="relative w-full pt-2 pb-2">
										<ButtonGroup class="w-full">
											<InputAddon>
												{#if featureCredential.provider === 'elevenlabs'}
													<ElevenLabsLogo size="6" />
												{:else if featureCredential.provider === 'gemini'}
													<GeminiLogo size="6" />
												{/if}
											</InputAddon>
											<Input
												id={`feature-api-key-${featureCredential.purpose}`}
												name="apiKey"
												autocomplete="off"
												placeholder="{featureCredential.providerLabel} API key"
												defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right font-mono"
											/>
											<Button
												type="submit"
												disabled={updatingClassCredentialPurpose !== null}
												class="rounded-l-none bg-orange text-white hover:bg-orange-dark"
											>
												{updatingClassCredentialPurpose === featureCredential.purpose
													? 'Saving...'
													: 'Save'}
											</Button>
										</ButtonGroup>
									</div>
								{/if}
							</form>
						{:else}
							<Label for={`feature-provider-${featureCredential.purpose}`} class="mb-1 text-sm"
								>{featureCredential.title}</Label
							>
							<Helper class="mb-3">{featureCredential.description}</Helper>
							<div
								class="mb-5 flex flex-row items-center gap-1.5"
								id={`feature-provider-${featureCredential.purpose}`}
							>
								{#if featureCredential.provider === 'elevenlabs'}
									<ElevenLabsLogo size="5" />
								{:else if featureCredential.provider === 'gemini'}
									<GeminiLogo size="5" />
								{/if}
								<span class="text-sm font-normal">{featureCredential.providerLabel}</span>
							</div>
							<Label class="mb-1 text-sm">API Key</Label>
							<div class="mb-1 font-mono text-sm font-normal">
								{slot.credential.redacted_api_key}
							</div>
							<Helper
								>This credential can't be changed because existing assistants may depend on it.</Helper
							>
						{/if}
					{/each}
				{:else}
					{#each visibleFeatureCredentialConfigs as featureCredential, i (featureCredential.purpose)}
						{#if i > 0}
							<hr class="my-5 border-gray-200" />
						{/if}
						<Label for={`feature-provider-${featureCredential.purpose}`} class="mb-1 text-sm"
							>{featureCredential.title}</Label
						>
						<Helper class="mb-3">{featureCredential.description}</Helper>
						<div
							class="mb-5 flex flex-row items-center gap-1.5"
							id={`feature-provider-${featureCredential.purpose}`}
						>
							{#if featureCredential.provider === 'elevenlabs'}
								<ElevenLabsLogo size="5" />
							{:else if featureCredential.provider === 'gemini'}
								<GeminiLogo size="5" />
							{/if}
							<span class="text-sm font-normal">{featureCredential.providerLabel}</span>
						</div>
						{@const isConfigured = isFeatureCredentialConfigured(
							featureCredential.provider,
							hasGeminiCredential,
							hasElevenlabsCredential
						)}
						<div class="mb-1 flex flex-row items-center gap-4">
							<Label class="text-sm">API Key</Label>
							{#if isConfigured === true}
								<div class="flex items-center gap-1">
									<CheckCircleOutline class="h-4 w-4 text-green-600" />
									<span class="text-sm font-normal text-green-600">Configured</span>
								</div>
							{:else if hasApiKeyReadError}
								<div class="flex items-center gap-1">
									<ExclamationCircleOutline class="h-4 w-4 text-red-600" />
									<span class="text-sm font-normal text-red-600">Unknown</span>
								</div>
							{:else}
								<div class="flex items-center gap-1">
									<ExclamationCircleOutline class="h-4 w-4 text-amber-600" />
									<span class="text-sm font-normal text-amber-600">Not configured</span>
								</div>
							{/if}
						</div>
						{#if isConfigured === false}
							<Helper>Contact a group admin to set the API key.</Helper>
						{:else if hasApiKeyReadError}
							<Helper>Unable to load this provider credential status right now.</Helper>
						{/if}
					{/each}
				{/if}
			</div>
		</div>
	{/if}

	{#if canManageClassUsers}
		<div class="grid gap-x-6 gap-y-8 pt-6 md:grid-cols-3">
			<div>
				<Heading customSize="text-xl font-bold" tag="h3"
					><Secondary class="text-3xl font-normal text-black">Users</Secondary></Heading
				>
				<Info>Manage users who have access to this group.</Info>
			</div>
			<div class="col-span-2">
				{#if ltiLinkedClasses.length > 0}
					<Accordion flush class="mb-2 rounded-lg border-2 border-gray-300 bg-gray-50">
						<AccordionItem
							bind:open={courseBridgeAccordionOpen}
							paddingFlush="px-5.5 py-3.5"
							class="text-gray-800"
							borderBottomClass=""
						>
							<div slot="header" class="mr-3 flex grow items-center justify-between gap-3">
								<div class="flex flex-row items-center gap-3">
									<CanvasLogo size="5" />
									<span class="text-lg font-medium">CourseBridge is active</span>
								</div>
								<div class="flex flex-row items-center gap-2">
									{#if !courseBridgeAccordionOpen}
										<div transition:fade={{ duration: 100 }}>
											<Button
												pill
												size="xs"
												class="border border-gray-700 bg-gradient-to-t from-gray-700 to-gray-600 !px-2.5 !py-1 text-white hover:from-gray-600 hover:to-gray-500"
												onclick={syncCourseBridgeRosterFromHeader}
												disabled={syncingCourseBridgeRoster ||
													removingLTIConnection ||
													$updatingApiKey}
											>
												{#if syncingCourseBridgeRoster}<Spinner
														class="me-1 h-4 w-4"
													/>{:else}<RefreshOutline class="me-1 h-4 w-4" />{/if}<span
													class="hidden sm:inline">Sync</span
												></Button
											>
										</div>
									{/if}
									<CourseBridgeSyncBadge
										type="default"
										label={`${ltiLinkedClasses.length} linked ${ltiLinkedClasses.length === 1 ? 'course' : 'courses'}`}
									/>
								</div>
							</div>
							<div class="-mt-4 text-sm text-gray-800">
								<p>
									This PingPong group is linked to the following courses through our CourseBridge
									LTI 1.3 integration. Course rosters are automatically synced with this group's
									user list about once every hour. Use the Sync button below to request an immediate
									sync. Users are not notified when they get added to this group through Course
									Bridge.
								</p>
								<p class="mt-2">
									Course members can also access your PingPong group by clicking the PingPong link
									in your course navigation menu.
								</p>
								<div class="mt-3 flex flex-row items-center justify-start">
									<Button
										pill
										size="xs"
										class="border border-gray-700 bg-gradient-to-t from-gray-700 to-gray-600 text-white hover:from-gray-600 hover:to-gray-500"
										onclick={syncCourseBridgeRoster}
										disabled={syncingCourseBridgeRoster || removingLTIConnection || $updatingApiKey}
									>
										{#if syncingCourseBridgeRoster}<Spinner
												class="me-2 h-4 w-4"
											/>{:else}<RefreshOutline class="me-2 h-4 w-4" />{/if}Sync roster</Button
									>
								</div>
								<div class="mt-3 mb-2 w-full">
									<div class="grid grid-cols-1 gap-2">
										{#each ltiLinkedClasses as linkedClass (linkedClass.id)}
											<div
												class="flex flex-row justify-between gap-1 rounded-xl border border-gray-200 bg-white p-4 shadow-xs"
											>
												<div class="flex flex-col gap-1">
													<div class="font-medium">
														{linkedClass.course_name ?? 'Unknown Course Name'}
													</div>
													<div class="text-sm text-gray-600">
														{linkedClass.course_term ?? 'Unknown Term'}
													</div>
													<div class="text-xs text-gray-500">
														Last sync: {linkedClass.last_synced
															? dayjs.utc(linkedClass.last_synced).fromNow()
															: 'never'}
													</div>
												</div>
												<div class="flex shrink-0 flex-row gap-1">
													<div
														class="flex h-8 w-8 items-center justify-center rounded-lg border border-gray-200 bg-white shadow-xs hover:bg-gray-50"
													>
														<QuestionCircleOutline class=" text-gray-600" />
													</div>
													<Tooltip
														defaultClass="flex flex-col text-wrap py-2 px-3 text-xs font-light"
														arrow={false}
														><span>Course ID: {linkedClass.course_id}</span>
														{#if linkedClass.canvas_account_name}<span
																>Canvas Account: {linkedClass.canvas_account_name}</span
															>
														{/if}
														<span>Client ID: {linkedClass.client_id}</span><span
															>LTI Registration ID: {linkedClass.registration_id}</span
														>
													</Tooltip>
													<button
														onclick={() => openDisconnectLTIModal(linkedClass.id)}
														ontouchstart={() => openDisconnectLTIModal(linkedClass.id)}
														disabled={removingLTIConnection}
														class="flex h-8 w-8 items-center justify-center rounded-lg border border-gray-200 bg-white shadow-xs hover:bg-gray-50"
													>
														<LinkBreakOutline class=" text-red-600" />
													</button>
													<Tooltip
														defaultClass="text-wrap py-2 px-3 text-xs font-light "
														arrow={false}>Remove connection</Tooltip
													>
													<Modal
														bind:open={disconnectLTIModalState[linkedClass.id]}
														size="sm"
														autoclose
													>
														<CanvasDisconnectModal
															canvasCourseCode={linkedClass.course_name || ''}
															introPhrase="While CourseBridge was enabled, your course users were imported when they launched PingPong or the course roster was synced."
															on:keep={() => removeLTIClassLink(linkedClass.id, true)}
															on:remove={() => removeLTIClassLink(linkedClass.id, false)}
														/>
													</Modal>
												</div>
											</div>
										{/each}
									</div>
								</div>
							</div>
						</AccordionItem>
					</Accordion>
				{/if}
				{#if canvasInstances.length > 0}
					{#if !data.class.lms_status || data.class.lms_status === 'none'}
						<Accordion flush class="mb-2 rounded-lg border-2 border-blue-200 bg-blue-50">
							<AccordionItem
								paddingFlush="px-5.5 py-3.5"
								class="text-blue-900"
								borderBottomClass=""
							>
								<div slot="header" class="mr-3 flex grow items-center justify-between gap-3">
									<div class="flex flex-row items-center gap-3">
										<CanvasLogo size="5" />
										<span class="text-lg font-medium"
											>Sync your PingPong group's users with Canvas</span
										>
									</div>
								</div>
								<div class="-mt-4 mb-4 flex flex-col gap-2 text-sm text-blue-900">
									<p>
										If you're teaching a course at a supported institution, link your PingPong group
										with your Canvas course to automatically sync your course roster with PingPong.
									</p>
									<p class="italic">
										Canvas Sync is being phased out in favor of our new CourseBridge LTI 1.3
										integration. If your institution supports CourseBridge, we recommend using that
										instead. We will stop supporting Canvas Sync later this year.
									</p>
								</div>
								<div class="flex grow-0 justify-between gap-1">
									<Button
										pill
										size="xs"
										class="border border-blue-900 bg-gradient-to-t from-blue-900 to-blue-800 text-white hover:from-blue-800 hover:to-blue-700"
									>
										Pick your institution...<ChevronSortOutline class="ms-2 h-4 w-4" /></Button
									>
									<Dropdown placement="bottom-start">
										{#each canvasInstances as instance (instance.tenant)}
											<DropdownItem
												onclick={() => redirectToCanvas(instance.tenant)}
												class="flex flex-col gap-1 tracking-wide"
											>
												<span>{instance.tenant_friendly_name}</span>
												<span class="text-xs font-light text-gray-700"
													>{instance.base_url.replace(/^https?:\/\//, '').replace(/\/$/, '')}</span
												>
											</DropdownItem>
										{/each}
									</Dropdown>
									<Button
										pill
										size="xs"
										class="border border-blue-dark-40 bg-white px-3 text-blue-dark-40 hover:bg-blue-light-50"
										onclick={dismissCanvasSync}
										ontouchstart={dismissCanvasSync}
									>
										<div class="flex flex-row gap-2">
											<EyeSlashOutline class="h-4 w-4" />Hide this option
										</div>
									</Button>
								</div>
							</AccordionItem>
						</Accordion>
					{:else if data.class.lms_status === 'authorized' && data.class.lms_user?.id && data.me.user?.id === data.class.lms_user?.id}
						<Alert color="yellow" defaultClass="p-4 gap-3 text-sm border-2">
							<div class="p-1.5">
								<div class="flex items-center gap-3">
									<CanvasLogo size="5" />
									<span class="text-lg font-medium"
										>Almost there: Select which Canvas class to sync</span
									>
								</div>
								<p class="mt-2 mb-4 text-sm">
									Your Canvas account is now connected to this PingPong group. Select which class
									you'd like to link with this PingPong group.
								</p>
								<div class="flex flex-row items-stretch gap-2">
									{#if canvasClasses.length > 0}
										<DropdownContainer
											optionNodes={classNodes}
											bind:dropdownOpen={classSelectDropdownOpen}
											bind:selectedOption={selectedClass}
											placeholder={selectedClassName}
											width="w-full"
										>
											<CanvasClassDropdownOptions
												{canvasClasses}
												{selectedClass}
												{updateSelectedClass}
												bind:classNodes
											/>
										</DropdownContainer>
										<div class="flex items-center gap-2">
											{#if canvasClassBeingVerified}
												<Spinner color="yellow" class="h-6 w-6" />
												<Tooltip
													defaultClass="text-wrap py-2 px-3 mr-5 text-sm font-light shadow-xs"
													arrow={false}
												>
													We're verifying your access to the class roster. This shouldn't take long.
												</Tooltip>
											{:else if canvasClassVerified}
												<CheckCircleOutline class="h-6 w-6 text-amber-800" />
												<Tooltip
													defaultClass="text-wrap py-2 px-3 mr-5 text-sm font-light shadow-xs"
													arrow={false}>Your access to the class roster has been verified.</Tooltip
												>
											{:else if canvasClassVerificationError}
												<ExclamationCircleOutline class="h-6 w-6 text-amber-800" />
												<Tooltip
													defaultClass="text-wrap py-2 px-3 mr-5 text-sm font-light shadow-xs"
													arrow={false}>{canvasClassVerificationError}</Tooltip
												>
											{:else if !canvasClassVerified}
												<CheckCircleOutline class="h-6 w-6 text-amber-800/25" />
												<Tooltip
													defaultClass="text-wrap py-2 px-3 mr-5 text-sm font-light shadow-xs"
													arrow={false}
												>
													We'll verify your permissions to access the class roster. Select a class
													to begin.
												</Tooltip>
											{/if}
											<Button
												pill
												size="xs"
												class="max-h-fit shrink-0 border border-amber-900 bg-gradient-to-t from-amber-900 to-amber-800 text-white hover:from-amber-800 hover:to-amber-700"
												onclick={saveSelectedClass}
												ontouchstart={saveSelectedClass}
												disabled={loadingCanvasClasses ||
													!selectedClass ||
													canvasClassBeingVerified ||
													!canvasClassVerified}
											>
												Save</Button
											>
											<Button
												pill
												size="xs"
												class="max-h-fit shrink-0 border border-gray-400 bg-gradient-to-t from-gray-100 to-gray-100 text-gray-800 hover:from-gray-200 hover:to-gray-100"
												disabled={loadingCanvasClasses || canvasClassBeingVerified}
												onclick={() => {
													$loadedCanvasClasses = [];
													selectedClass = '';
													canvasClassVerified = false;
													canvasClassBeingVerified = false;
													canvasClassVerificationError = '';
													classSelectDropdownOpen = false;
												}}
												ontouchstart={() => {
													$loadedCanvasClasses = [];
													selectedClass = '';
													canvasClassVerified = false;
													canvasClassBeingVerified = false;
													canvasClassVerificationError = '';
													classSelectDropdownOpen = false;
												}}
											>
												Cancel</Button
											>
										</div>
									{:else}
										<div class="flex grow flex-row items-center justify-between gap-2">
											<Button
												pill
												size="xs"
												class="border border-amber-900 bg-gradient-to-t from-amber-900 to-amber-800 text-white hover:from-amber-800 hover:to-amber-700"
												onclick={loadCanvasClasses}
												ontouchstart={loadCanvasClasses}
											>
												{#if loadingCanvasClasses}<Spinner
														color="white"
														class="me-2 h-4 w-4"
													/>{:else}<LinkOutline class="me-2 h-4 w-4" />{/if}Load your classes</Button
											>
											<Button
												pill
												size="xs"
												class="border border-amber-900 text-amber-900 hover:bg-amber-900 hover:bg-gradient-to-t hover:from-amber-800 hover:to-amber-700 hover:text-white"
												disabled={removingCanvasConnection || syncingCanvasClass || $updatingApiKey}
												onclick={() => removeCanvasConnection(false)}
												ontouchstart={() => removeCanvasConnection(false)}
											>
												{#if removingCanvasConnection}<Spinner
														color="custom"
														customColor="fill-amber-900"
														class="me-2 h-4 w-4"
													/>{:else}<UserRemoveSolid class="me-2 h-4 w-4" />{/if}Disconnect Canvas
												account</Button
											>
										</div>
									{/if}
								</div>
							</div>
						</Alert>
					{:else if data.class.lms_status === 'authorized'}
						<Accordion flush class="mb-2 rounded-lg border-2 border-yellow-300 bg-yellow-50">
							<AccordionItem
								paddingFlush="px-5.5 py-3.5"
								class="text-yellow-800"
								borderBottomClass=""
							>
								<div slot="header" class="mr-3 flex grow items-center justify-between gap-3">
									<div class="flex flex-row items-center gap-3">
										<CanvasLogo size="5" />
										<span class="text-lg font-medium">Canvas Sync setup in process</span>
									</div>
								</div>
								<div class="-mt-4 mb-4 text-sm text-yellow-800">
									<p>
										{data.class.lms_user?.name || 'Someone in your course'} has linked their Canvas account
										with this group. Once they have selected a course to sync with this group, PingPong
										will automatically sync the course's roster.
									</p>
									<p class="mt-2 text-sm">
										Need to link your own account? You can disconnect their Canvas account from this
										PingPong group.
									</p>
								</div>
								<div class="flex gap-2">
									<Button
										pill
										size="xs"
										class="border border-amber-900 text-amber-900 hover:bg-amber-900 hover:bg-gradient-to-t hover:from-amber-800 hover:to-amber-700 hover:text-white"
										disabled={removingCanvasConnection}
										onclick={() => removeCanvasConnection(false)}
										ontouchstart={() => removeCanvasConnection(false)}
									>
										{#if removingCanvasConnection}<Spinner
												color="custom"
												customColor="fill-amber-900"
												class="me-2 h-4 w-4"
											/>{:else}<UserRemoveSolid class="me-2 h-4 w-4" />{/if}Disconnect Canvas
										account</Button
									>
								</div>
							</AccordionItem>
						</Accordion>
					{:else if data.class.lms_status === 'linked' && data.class.lms_user?.id && data.me.user?.id === data.class.lms_user?.id}
						<Accordion flush class="mb-2 rounded-lg border-2 border-green-300 bg-green-50">
							<AccordionItem
								bind:open={canvasSyncOwnAccordionOpen}
								paddingFlush="px-5.5 py-3.5"
								class="text-green-800"
								borderBottomClass=""
							>
								<div slot="header" class="mr-3 flex grow items-center justify-between gap-3">
									<div class="flex flex-row items-center gap-3">
										<CanvasLogo size="5" />
										<span class="text-lg font-medium">Canvas Sync is active</span>
									</div>
									{#if !canvasSyncOwnAccordionOpen}
										<div
											class="flex flex-row items-center gap-2"
											transition:fade={{ duration: 100 }}
										>
											<Button
												pill
												size="xs"
												class="border border-green-900 bg-gradient-to-t from-green-800 to-green-700 !px-2.5 !py-1 text-white hover:from-green-700 hover:to-green-600"
												onclick={syncClassFromHeader}
												disabled={syncingCanvasClass || $updatingApiKey}
											>
												{#if syncingCanvasClass}<Spinner
														color="white"
														class="me-1 h-4 w-4"
													/>{:else}<RefreshOutline class="me-1 h-4 w-4" />{/if}<span
													class="hidden sm:inline">Sync</span
												></Button
											>
											<CourseBridgeSyncBadge
												type="success"
												label={`Last sync: ${
													data.class.lms_last_synced
														? dayjs.utc(data.class.lms_last_synced).fromNow()
														: 'never'
												}`}
											/>
										</div>
									{/if}
								</div>
								<div class="-mt-4 mb-4 text-sm text-green-800">
									<p>
										This PingPong group is linked to <span class="font-semibold"
											>{canvasLinkedClass?.name}</span
										>
										on Canvas through the Canvas API. The class roster is automatically synced with this
										group's user list about once every hour. Use the Sync button below to request an immediate
										sync. Users are not notified when they get added to this group through Canvas Sync.
									</p>
									<p class="mt-2">
										Last sync: {data.class.lms_last_synced
											? dayjs.utc(data.class.lms_last_synced).fromNow()
											: 'never'}
									</p>
								</div>
								<div class="flex flex-row items-center justify-between">
									<Button
										pill
										size="xs"
										class="border border-green-900 bg-gradient-to-t from-green-800 to-green-700 text-white hover:from-green-700 hover:to-green-600"
										onclick={syncClass}
										disabled={syncingCanvasClass || $updatingApiKey}
									>
										{#if syncingCanvasClass}<Spinner color="white" class="me-2 h-4 w-4" />Syncing
											roster...{:else}<RefreshOutline class="me-2 h-4 w-4" />Sync roster{/if}</Button
									>
									<Button
										pill
										size="xs"
										class="border border-green-900 text-green-900 hover:bg-green-900 hover:bg-gradient-to-t hover:from-green-800 hover:to-green-700 hover:text-white"
										disabled={syncingCanvasClass || $updatingApiKey}
									>
										<AdjustmentsHorizontalOutline class="me-2 h-4 w-4" />Edit Canvas Sync</Button
									>
									<Dropdown bind:open={editDropdownOpen}>
										<DropdownItem onclick={() => (disconnectClass = true)}>
											<div class="flex flex-row items-center gap-2">
												<div
													class="flex h-8 w-8 items-center justify-center rounded-full border border-green-800 bg-green-800 text-white"
												>
													<SortHorizontalOutline class="m-2 h-4 w-4" />
												</div>
												Sync another class
											</div>
										</DropdownItem>

										<DropdownItem onclick={() => (disconnectCanvas = true)}>
											<div class="flex flex-row items-center gap-2">
												{#if removingCanvasConnection}
													<div class="flex h-8 w-8 items-center justify-center">
														<Spinner color="custom" customColor="fill-green-800" class="h-5 w-5" />
													</div>
												{:else}
													<div
														class="flex h-8 w-8 items-center justify-center rounded-full border border-green-800 bg-green-800 text-white"
													>
														<UserRemoveSolid class="ms-1 h-4 w-4" />
													</div>{/if}
												Disconnect Canvas account
											</div></DropdownItem
										>
										<Modal bind:open={disconnectCanvas} size="sm" autoclose>
											<CanvasDisconnectModal
												canvasCourseCode={data.class.lms_class?.course_code || ''}
												on:keep={() => removeCanvasConnection(true)}
												on:remove={() => removeCanvasConnection(false)}
											/>
										</Modal>
										<Modal bind:open={disconnectClass} size="sm" autoclose>
											<CanvasDisconnectModal
												canvasCourseCode={data.class.lms_class?.course_code || ''}
												on:keep={() => deleteClassSync(true)}
												on:remove={() => deleteClassSync(false)}
											/>
										</Modal>
									</Dropdown>
								</div>
							</AccordionItem>
						</Accordion>
					{:else if data.class.lms_status === 'linked'}
						<Accordion flush class="mb-2 rounded-lg border-2 border-green-300 bg-green-50">
							<AccordionItem
								bind:open={canvasSyncOtherAccordionOpen}
								paddingFlush="px-5.5 py-3.5"
								class="text-green-800"
								borderBottomClass=""
							>
								<div slot="header" class="mr-3 flex grow items-center justify-between gap-3">
									<div class="flex flex-row items-center gap-3">
										<CanvasLogo size="5" />
										<span class="text-lg font-medium">Canvas Sync is active</span>
									</div>
									{#if !canvasSyncOtherAccordionOpen}
										<div
											class="flex flex-row items-center gap-2"
											transition:fade={{ duration: 100 }}
										>
											<Button
												pill
												size="xs"
												class="border border-green-900 bg-gradient-to-t from-green-800 to-green-700 !px-2.5 !py-1 text-white hover:from-green-700 hover:to-green-600"
												onclick={syncClassFromHeader}
												disabled={syncingCanvasClass || $updatingApiKey}
											>
												{#if syncingCanvasClass}<Spinner
														color="white"
														class="me-1 h-4 w-4"
													/>{:else}<RefreshOutline class="me-1 h-4 w-4" />{/if}<span
													class="hidden sm:inline">Sync</span
												></Button
											>
											<CourseBridgeSyncBadge
												type="success"
												label={`Last sync: ${
													data.class.lms_last_synced
														? dayjs.utc(data.class.lms_last_synced).fromNow()
														: 'never'
												}`}
											/>
										</div>
									{/if}
								</div>
								<div class="-mt-4 mb-4 text-sm text-green-800">
									<p>
										This PingPong group is linked to <span class="font-semibold"
											>{canvasLinkedClass?.name}</span
										>
										on Canvas through the Canvas API. The class roster is automatically synced with this
										group's user list about once every hour.
									</p>
									<p class="mt-2">
										Last sync: {data.class.lms_last_synced
											? dayjs.utc(data.class.lms_last_synced).fromNow()
											: 'never'}
									</p>
									<p class="mt-2 text-sm">
										{data.class.lms_user?.name || 'Someone in your course'} has linked their Canvas account
										with this group. Need to link your own account? You can disconnect their Canvas account
										from this PingPong group.
									</p>
								</div>
								<div class="flex gap-2">
									<Button
										pill
										size="xs"
										class="border border-green-900 bg-gradient-to-t from-green-800 to-green-700 text-white hover:from-green-700 hover:to-green-600"
										onclick={syncClass}
										disabled={syncingCanvasClass || $updatingApiKey}
									>
										{#if syncingCanvasClass}<Spinner color="white" class="me-2 h-4 w-4" />Syncing
											roster...{:else}<RefreshOutline class="me-2 h-4 w-4" />Sync roster{/if}</Button
									>
									<Button
										pill
										size="xs"
										class="border border-green-900 text-green-900 hover:bg-green-900 hover:bg-gradient-to-t hover:from-green-800 hover:to-green-700 hover:text-white"
										disabled={removingCanvasConnection}
										onclick={() => (disconnectCanvas = true)}
										ontouchstart={() => (disconnectCanvas = true)}
									>
										{#if removingCanvasConnection}<Spinner
												color="custom"
												customColor="fill-green-900"
												class="me-2 h-4 w-4"
											/>{:else}<UserRemoveSolid class="me-2 h-4 w-4" />{/if}Disconnect Canvas
										account</Button
									>
								</div>
								<Modal bind:open={disconnectCanvas} size="sm" autoclose>
									<CanvasDisconnectModal
										canvasCourseCode={data.class.lms_class?.course_code || ''}
										on:keep={() => removeCanvasConnection(true)}
										on:remove={() => removeCanvasConnection(false)}
									/>
								</Modal>
							</AccordionItem>
						</Accordion>
					{:else if data.class.lms_status === 'error' && data.class.lms_user?.id && data.me.user?.id === data.class.lms_user?.id}
						<Alert color="red" defaultClass="p-4 gap-3 text-sm border-2">
							<div class="p-1.5">
								<div class="flex items-center gap-3">
									<CanvasLogo size="5" />
									<span class="text-lg font-medium">Important: Reconnect your Canvas account</span>
								</div>
								<p class="mt-2 text-sm">
									We faced an issue when trying to get the class roster from your Canvas account.
									Use the reconnection button below to reauthorize Pingpong to access your Canvas
									account and ensure uninterrupted syncing of your class roster.
								</p>
								<p class="mt-2 mb-4 text-sm">
									Last sync: {data.class.lms_last_synced
										? dayjs.utc(data.class.lms_last_synced).fromNow()
										: 'never'}
								</p>
								<div class="flex flex-row items-center justify-between">
									<Button
										pill
										size="xs"
										class="border border-red-900 bg-gradient-to-t from-red-800 to-red-700 text-white hover:from-red-700 hover:to-red-600"
										disabled={removingCanvasConnection}
										onclick={reconnectCanvasAccount}
										ontouchstart={reconnectCanvasAccount}
									>
										<RefreshOutline class="me-2 h-4 w-4" />Reconnect Canvas account</Button
									>
									<Button
										pill
										size="xs"
										class="border border-red-900 text-red-900 hover:bg-red-900 hover:bg-gradient-to-t hover:from-red-800 hover:to-red-700 hover:text-white"
										disabled={removingCanvasConnection}
										onclick={() => (disconnectCanvas = true)}
										ontouchstart={() => (disconnectCanvas = true)}
									>
										{#if removingCanvasConnection}<Spinner
												color="custom"
												customColor="fill-red-900"
												class="me-2 h-4 w-4"
											/>{:else}<UserRemoveSolid class="me-2 h-4 w-4" />{/if}Disconnect Canvas
										account</Button
									>
								</div>
								<Modal bind:open={disconnectCanvas} size="sm" autoclose>
									<CanvasDisconnectModal
										canvasCourseCode={data.class.lms_class?.course_code || ''}
										on:keep={() => removeCanvasConnection(true)}
										on:remove={() => removeCanvasConnection(false)}
									/>
								</Modal>
							</div>
						</Alert>
					{:else if data.class.lms_status === 'error'}
						<Alert color="red" defaultClass="p-4 gap-3 text-sm border-2">
							<div class="p-1.5">
								<div class="flex items-center gap-3">
									<CanvasLogo size="5" />
									<span class="text-lg font-medium"
										>Important: Error connecting to linked Canvas account</span
									>
								</div>
								<p class="mt-2 text-sm">
									{data.class.lms_user?.name || 'Someone in your course'} has linked their Canvas account
									with this group. However, we faced an issue when trying to connect to their Canvas account.
									Ask {data.class.lms_user?.name || 'them'} to reauthorize Pingpong to access your Canvas
									account through this page and ensure uninterrupted syncing of your class roster.
								</p>
								<p class="mt-2 mb-4 text-sm">
									Last sync: {data.class.lms_last_synced
										? dayjs.utc(data.class.lms_last_synced).fromNow()
										: 'never'}
								</p>
								<p class="mt-2 mb-4 text-sm">
									{data.class.lms_user?.name || 'Someone in your course'} has linked their Canvas account
									with this group. Need to link your own account? You can disconnect their Canvas account
									from this PingPong group.
								</p>
								<div class="flex gap-2">
									<Button
										pill
										size="xs"
										class="border border-red-900 text-red-900 hover:bg-red-900 hover:bg-gradient-to-t hover:from-red-800 hover:to-red-700 hover:text-white"
										disabled={removingCanvasConnection}
										onclick={() => (disconnectCanvas = true)}
										ontouchstart={() => (disconnectCanvas = true)}
									>
										{#if removingCanvasConnection}<Spinner
												color="custom"
												customColor="fill-green-900"
												class="me-2 h-4 w-4"
											/>{:else}<UserRemoveSolid class="me-2 h-4 w-4" />{/if}Disconnect Canvas
										account</Button
									>
								</div>
								<Modal bind:open={disconnectCanvas} size="sm" autoclose>
									<CanvasDisconnectModal
										canvasCourseCode={data.class.lms_class?.course_code || ''}
										on:keep={() => removeCanvasConnection(true)}
										on:remove={() => removeCanvasConnection(false)}
									/>
								</Modal>
							</div>
						</Alert>
					{/if}
				{/if}
				<div class="mb-4">
					<!-- Update the user view when we finish batch adding users. -->
					<!-- Uses a variable for times users have been bulk added -->
					{#key timesAdded}
						<ViewUsers {fetchUsers} {classId} currentUserId={data.me.user?.id} {currentUserRole} />
					{/key}
				</div>
				<div class="flex flex-row justify-between">
					<Button
						pill
						size="md"
						class="bg-orange text-white hover:bg-orange-dark"
						onclick={() => {
							usersModalOpen = true;
						}}
						ontouchstart={() => {
							usersModalOpen = true;
						}}>Invite new users</Button
					>
					{#if data.class.lms_status === 'dismissed'}
						<Button
							pill
							size="md"
							class="border border-blue-dark-40 bg-white text-blue-dark-40 hover:bg-blue-light-50"
							onclick={enableCanvasSync}
							ontouchstart={enableCanvasSync}
						>
							<div class="flex flex-row gap-2"><CanvasLogo size="5" />Set up Canvas Sync</div>
						</Button>
					{/if}
				</div>
				{#if usersModalOpen}
					<Modal bind:open={usersModalOpen} title="Invite new users" dismissable={false}>
						<BulkAddUsers
							{permissions}
							className={data.class.name}
							classId={data.class.id}
							isPrivate={makePrivate}
							on:cancel={() => (usersModalOpen = false)}
							on:close={resetInterface}
							role="student"
						/>
					</Modal>
				{/if}
			</div>
		</div>
	{/if}

	{#if canUploadClassFiles}
		<div class="grid gap-x-6 gap-y-8 pt-6 md:grid-cols-3">
			<div>
				<Heading tag="h3" customSize="text-xl font-bold"
					><Secondary class="text-3xl font-normal text-black">Shared Files</Secondary></Heading
				>
				<Info
					>Upload files for use in assistants. Group files are available to everyone in the group
					with permissions to create an assistant. Files must be under {maxUploadSize}. See the
					<a
						href="https://platform.openai.com/docs/api-reference/files/create"
						rel="noopener noreferrer"
						target="_blank"
						class="underline">OpenAI API docs</a
					> for more information.
				</Info>
			</div>
			<div class="col-span-2">
				{#if !hasApiKey}
					<div class="mb-4 text-gray-400">
						You need to set an API key before you can upload files.
					</div>
				{:else}
					<div class="my-4">
						<FileUpload
							drop
							accept={data.uploadInfo.fileTypes({
								code_interpreter: true,
								file_search: true,
								vision: false
							})}
							maxSize={data.uploadInfo.class_file_max_size}
							upload={uploadFile}
							on:change={handleNewFiles}
							on:error={(e) => sadToast(e.detail.message)}
						>
							<CloudArrowUpOutline size="lg" slot="icon" class="text-gray-500" />
							<span slot="label" class="ml-2 text-gray-500"
								>Click or drag & drop to upload files.</span
							>
						</FileUpload>
					</div>
					<div class="flex flex-wrap gap-2">
						{#each allFiles as file, idx (idx)}
							<FilePlaceholder
								mimeType={data.uploadInfo.mimeType}
								info={file}
								on:delete={removeFile}
							/>
						{/each}
					</div>
				{/if}
			</div>
		</div>
	{/if}
</div>
