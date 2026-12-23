<script lang="ts">
	import {
		Helper,
		Button,
		Checkbox,
		Label,
		Input,
		Heading,
		Textarea,
		Modal,
		Select,
		type SelectOptionType,
		Badge,
		Accordion,
		AccordionItem,
		Range,
		ButtonGroup,
		RadioButton,
		InputAddon,
		Tooltip,
		Spinner
	} from 'flowbite-svelte';
	import type {
		Tool,
		ServerFile,
		FileUploadInfo,
		MCPServerToolInput,
		MCPAuthType,
		LectureVideoAssistantEditorPolicy as LectureVideoEditorPolicy
	} from '#lib/api.ts';
	import { beforeNavigate, goto, invalidate } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { browser } from '$app/env';
	import * as api from '#lib/api.ts';
	import { setsEqual } from '#lib/set.ts';
	import {
		getAssistantModelModes,
		getEffectiveReasoningEffort,
		getEffectiveTemperature
	} from '#lib/assistantModelModes.ts';

	import { happyToast, sadToast } from '#lib/toast.ts';
	import { errorMessage as formatErrorMessage } from '#lib/errors.ts';
	import { normalizeNewlines } from '#lib/content.js';
	import { humanSize } from '#lib/size.ts';
	import {
		CloseOutline,
		ImageOutline,
		QuestionCircleSolid,
		ArrowUpRightFromSquareOutline,
		CogOutline,
		LockSolid,
		BanOutline,
		FileImageOutline,
		ArrowLeftOutline,
		ArrowRightOutline,
		HeartSolid,
		LightbulbSolid,
		MessageDotsSolid,
		MessageDotsOutline,
		MicrophoneOutline,
		MicrophoneSolid,
		ArchiveOutline,
		FileVideoOutline,
		FilePdfOutline,
		BookOpenOutline,
		BookOpenSolid,
		ClapperboardPlaySolid,
		ClapperboardPlayOutline,
		CheckCircleOutline,
		ExclamationCircleOutline,
		RefreshOutline,
		PlusOutline,
		TrashBinOutline,
		QuestionCircleOutline,
		CheckOutline,
		ClipboardCheckOutline,
		WandMagicSparklesOutline,
		MapPinAltOutline
	} from 'flowbite-svelte-icons';
	import MultiSelectWithUpload from '#lib/components/MultiSelectWithUpload.svelte';
	import { writable, type Writable } from 'svelte/store';
	import { loading, loadingMessage } from '#lib/stores/general.ts';
	import ModelDropdownOptions from '#lib/components/ModelDropdownOptions.svelte';
	import DropdownContainer from '#lib/components/DropdownContainer.svelte';
	import DropdownHeader from '#lib/components/DropdownHeader.svelte';
	import DropdownFooter from '#lib/components/DropdownFooter.svelte';
	import ConfirmationModal from '#lib/components/ConfirmationModal.svelte';
	import DropdownBadge from '#lib/components/DropdownBadge.svelte';
	import StatusErrors from '#lib/components/StatusErrors.svelte';
	import { page } from '#lib/stores/page.ts';
	import {
		computeLatestIncidentTimestamps,
		filterLatestIncidentUpdates
	} from '#lib/statusUpdates.ts';
	import { tick } from 'svelte';
	import { onDestroy } from 'svelte';
	import { slide } from 'svelte/transition';
	import WebSourceChip from '#lib/components/WebSourceChip.svelte';
	import MCPServerModal from '#lib/components/MCPServerModal.svelte';
	import PdfPageViewer from '#lib/components/PdfPageViewer.svelte';
	import LectureSlideFilmstrip from '#lib/components/LectureSlideFilmstrip.svelte';
	import {
		applyLectureSlideContentJson as applyLectureSlideContentJsonDocument,
		buildLectureSlideContentJson,
		parseLectureSlideContentJson as parseLectureSlideContentJsonDocument,
		type LectureSlideContentJson
	} from '#lib/lectureSlideContentJson.ts';
	import {
		LECTURE_PRONUNCIATION_EXAMPLE,
		lecturePronunciationError
	} from '#lib/lecturePronunciation.ts';
	import { deriveLectureSlideProcessingTriggers } from '#lib/lectureSlideProcessing.ts';
	import { replaceLectureSlideVisual } from '#lib/lectureSlideReplacement.ts';
	import {
		defaultLectureSlideContextFileMetadata,
		lectureSlideContextFileInstructionsLabel,
		lectureSlideContextFileMetadataSignature,
		lectureSlideContextFileUsageHint,
		usesLectureSlideContextFileUsageMode,
		LECTURE_SLIDE_CONTEXT_FILE_KIND_OPTIONS,
		LECTURE_SLIDE_CONTEXT_FILE_USAGE_OPTIONS
	} from '#lib/lectureSlideContextFiles.ts';
	import LectureSlideContextFileInstructionsModal from '#lib/components/LectureSlideContextFileInstructionsModal.svelte';
	import ElevenLabsProfileSettings from '#lib/components/ElevenLabsProfileSettings.svelte';
	import { configForAssistant } from '#lib/elevenlabsConfig.ts';
	import { SvelteSet } from 'svelte/reactivity';
	export let data;
	$: lectureVideoDefaultInstructions = data.lectureLessonEditorConfig?.instructions || '';
	$: lectureVideoDefaultGenerationPrompt = data.lectureLessonEditorConfig?.generation_prompt || '';
	$: lectureSlideDefaultGenerationPrompt =
		data.lectureLessonEditorConfig?.lecture_slide_generation_prompt || '';
	$: lectureSlideDefaultNarrationPrompt =
		data.lectureLessonEditorConfig?.lecture_slide_narration_prompt || '';
	$: lectureSlideDefaultInstructions =
		data.lectureLessonEditorConfig?.lecture_slides_instructions || '';
	const SUPPORTED_LECTURE_VIDEO_QUESTION_TYPES = new Set<api.LectureVideoQuestionType>([
		'single_select',
		'open_ended'
	]);
	const DEFAULT_LECTURE_VIDEO_MANIFEST = {
		version: 1,
		questions: [
			{
				type: 'single_select',
				question_text: '',
				intro_text: '',
				stop_offset_ms: 0,
				options: [
					{
						option_text: '',
						post_answer_text: '',
						continue_offset_ms: 0,
						correct: true
					},
					{
						option_text: '',
						post_answer_text: '',
						continue_offset_ms: 0,
						correct: false
					}
				]
			}
		]
	};
	const DEFAULT_VIDEO_DESCRIPTION_DURATION_MS = 30_000;
	const MIN_VIDEO_DESCRIPTION_DURATION_MS = 5_000;
	const MAX_VIDEO_DESCRIPTION_DURATION_MS = 300_000;
	const VIDEO_DESCRIPTION_DURATION_STEP_MS = 5_000;
	const DEFAULT_ELEVENLABS_STABILITY = 0.5;
	const DEFAULT_ELEVENLABS_SIMILARITY_BOOST = 0.8;
	const DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST = true;
	const DEFAULT_ELEVENLABS_STYLE = 0.0;
	const DEFAULT_ELEVENLABS_SPEED = 1.0;
	let lectureSlideQuestionDraftCounter = 0;
	const nextLectureSlideQuestionDraftId = () =>
		`lecture-slide-question-draft-${lectureSlideQuestionDraftCounter++}`;
	const lectureSlideQuestionDraftSequence = (clientId: string) => {
		const sequence = Number(clientId.replace('lecture-slide-question-draft-', ''));
		return Number.isFinite(sequence) ? sequence : 0;
	};

	type LectureVideoOptionInput = {
		option_text: string;
		post_answer_text: string;
		continue_offset_ms: number;
		correct: boolean;
	};

	type LectureVideoQuestionInput = {
		type: string;
		passing_criteria?: string | null;
		allow_skip?: boolean;
		question_text: string;
		intro_text: string;
		stop_offset_ms: number;
		options?: LectureVideoOptionInput[];
	};

	type LectureVideoManifestInput = {
		version?: number;
		questions: LectureVideoQuestionInput[];
		word_level_transcription?: {
			id: string;
			word: string;
			start?: number;
			end?: number;
			start_offset_ms?: number;
			end_offset_ms?: number;
		}[];
		video_descriptions?: {
			start_offset_ms: number;
			end_offset_ms: number;
			description: string;
		}[];
		summary_checkpoints?: {
			end_offset_ms: number;
			summary: string;
		}[];
		moment_contexts?: {
			center_offset_ms: number;
			start_offset_ms: number;
			end_offset_ms: number;
			before: string;
			at: string;
			after: string;
		}[];
	};

	type LectureSlideQuestionDraftOption = api.LectureSlideQuestionOptionInput & {
		client_id: string;
	};

	type LectureSlideQuestionDraft = Omit<api.LectureSlideQuestionInput, 'options'> & {
		client_id: string;
		mode: api.LectureSlideQuestionDraftMode;
		options: LectureSlideQuestionDraftOption[];
	};
	type LectureSlideContentDraft = api.LectureSlideContentItemInput & {
		id: number;
		position: number;
		title?: string | null;
		extracted_text?: string | null;
		image_description?: string | null;
		media_url?: string | null;
		media_content_type?: string | null;
		media_filename?: string | null;
		media_has_audio?: boolean | null;
		media_duration_ms?: number | null;
		media_width_px?: number | null;
		media_height_px?: number | null;
	};

	const lectureSlidePageToDraft = (page: api.LectureSlidePage): LectureSlideContentDraft => ({
		id: page.id,
		position: page.position,
		content_kind: page.content_kind || 'slide',
		video_muted: page.video_muted ?? false,
		source_page_number: page.source_page_number ?? page.position,
		title: page.title,
		extracted_text: page.extracted_text,
		image_description: page.image_description,
		media_stored_object_id: page.media_stored_object_id,
		media_url: page.media_url,
		media_content_type: page.media_content_type,
		media_filename: page.media_filename,
		media_has_audio: page.media_has_audio,
		media_duration_ms: page.media_duration_ms,
		media_width_px: page.media_width_px,
		media_height_px: page.media_height_px,
		user_notes: page.user_notes || '',
		narration_text:
			(page.content_kind || 'slide') === 'video' && !page.video_muted
				? ''
				: page.narration_text || ''
	});

	const lectureSlidePagesToDrafts = (
		pages: api.LectureSlidePage[],
		slideCount: number
	): LectureSlideContentDraft[] =>
		pages.length
			? pages.map(lectureSlidePageToDraft)
			: Array.from({ length: slideCount }, (_, position) => ({
					id: -(position + 1),
					position,
					content_kind: 'slide',
					source_page_number: position,
					user_notes: '',
					narration_text: ''
				}));

	const lectureSlideDraftToContentItem = (
		page: LectureSlideContentDraft
	): api.LectureSlideContentItemInput => ({
		content_kind: page.content_kind,
		video_muted: page.video_muted ?? false,
		source_page_number: page.content_kind === 'slide' ? page.source_page_number : undefined,
		media_stored_object_id: page.content_kind === 'slide' ? undefined : page.media_stored_object_id,
		user_notes: page.user_notes,
		narration_text:
			page.content_kind === 'video' && !page.video_muted ? undefined : page.narration_text
	});

	const lectureSlideDraftToPageNotes = (
		page: LectureSlideContentDraft
	): api.LectureSlidePageNotes => ({
		position: page.position,
		user_notes: page.user_notes,
		narration_text:
			page.content_kind === 'video' && !page.video_muted ? undefined : page.narration_text
	});

	const lectureSlideQuestionTypeDetails: {
		type: api.LectureSlideQuestionType;
		label: string;
		tagline: string;
		icon: typeof ClipboardCheckOutline;
	}[] = [
		{
			type: 'single_select',
			label: 'Multiple choice',
			tagline: 'Students pick an answer',
			icon: CheckCircleOutline
		},
		{
			type: 'open_ended',
			label: 'Open-ended',
			tagline: 'Students explain in chat',
			icon: MessageDotsOutline
		}
	];

	const lectureSlideQuestionModeDetails: Record<
		api.LectureSlideQuestionDraftMode,
		{
			label: string;
			tagline: string;
			description: string;
			result: string;
			icon: typeof ClipboardCheckOutline;
		}
	> = {
		complete: {
			label: 'Full question',
			tagline: 'You write it',
			description: 'Write the prompt, narration, answers, and correct choice.',
			result: 'Saved exactly as written. The model will not add another question here.',
			icon: ClipboardCheckOutline
		},
		partial: {
			label: 'Draft for model',
			tagline: 'You start, AI finishes',
			description: 'Add any prompt, narration, answer, or correct-answer hints you have.',
			result: 'The model will keep your hints and fill in the missing details.',
			icon: WandMagicSparklesOutline
		},
		marker: {
			label: 'Marker only',
			tagline: 'AI writes it',
			description: 'Only choose the slide break where a question belongs.',
			result: 'The model will add a question at this slide break.',
			icon: MapPinAltOutline
		}
	};

	const lectureSlideQuestionInputToDraft = (
		question: api.LectureSlideQuestionInput
	): LectureSlideQuestionDraft => ({
		id: question.id,
		client_id: nextLectureSlideQuestionDraftId(),
		mode: question.mode || 'complete',
		slide_position: question.slide_position,
		type: question.type || 'single_select',
		passing_criteria: question.passing_criteria || null,
		allow_skip: question.allow_skip || false,
		question_text: question.question_text,
		intro_text: question.intro_text || '',
		options: question.options.map((option) => ({
			id: option.id,
			client_id: nextLectureSlideQuestionDraftId(),
			option_text: option.option_text,
			post_answer_text: option.post_answer_text || '',
			correct: question.mode === 'partial' || question.options.length > 1 ? option.correct : false
		}))
	});

	const currentLectureSlideQuestionDraftInputs = (lectureSlideConfig = data.lectureSlideConfig) =>
		lectureSlideConfig?.question_drafts ||
		(lectureSlideConfig?.questions || []).map((question) => ({
			id: question.id,
			mode: 'complete' as api.LectureSlideQuestionDraftMode,
			slide_position: question.slide_position,
			type: question.type || 'single_select',
			passing_criteria: question.passing_criteria || null,
			allow_skip: question.allow_skip || false,
			question_text: question.question_text,
			intro_text: question.intro_text || '',
			options: question.options.map((option) => ({
				id: option.id,
				option_text: option.option_text,
				post_answer_text: option.post_answer_text || '',
				correct: option.correct
			}))
		}));

	const hydrateLectureSlideQuestionDrafts = (questions: api.LectureSlideQuestionInput[]) => {
		const selectedQuestion = lectureSlideQuestionDrafts.find(
			(question) => question.client_id === selectedLectureSlideQuestionClientId
		);
		const nextDrafts = questions.map(lectureSlideQuestionInputToDraft);
		lectureSlideQuestionDrafts = nextDrafts;
		selectedLectureSlideQuestionClientId =
			selectedQuestion?.id == null
				? null
				: nextDrafts.find((question) => question.id === selectedQuestion.id)?.client_id || null;
		hasSetLectureSlideQuestionDrafts = true;
	};

	const lectureSlideQuestionDraftToInput = (
		question: LectureSlideQuestionDraft
	): api.LectureSlideQuestionInput => ({
		id: question.id,
		mode: question.mode,
		slide_position: question.slide_position,
		type: question.type || 'single_select',
		passing_criteria: question.passing_criteria || null,
		allow_skip: question.allow_skip || false,
		question_text: question.mode === 'marker' ? '' : question.question_text.trim(),
		intro_text: question.mode === 'marker' ? '' : question.intro_text.trim(),
		intro_tts_text: null,
		options:
			question.mode === 'marker' || question.type === 'open_ended'
				? []
				: question.options.map((option) => ({
						id: option.id,
						option_text: option.option_text.trim(),
						post_answer_text: option.post_answer_text.trim(),
						post_answer_tts_text: null,
						correct: option.correct
					}))
	});

	const lectureSlideQuestionComparable = (question: LectureSlideQuestionDraft) => ({
		mode: question.mode,
		slide_position: question.slide_position,
		type: question.type || 'single_select',
		passing_criteria: question.passing_criteria || null,
		allow_skip: question.allow_skip || false,
		question_text: question.question_text.trim(),
		intro_text: question.intro_text.trim(),
		options: question.options.map((option) => ({
			option_text: option.option_text.trim(),
			post_answer_text: option.post_answer_text.trim(),
			correct: option.correct
		}))
	});

	const lectureSlideContentJsonDocument = (): LectureSlideContentJson =>
		buildLectureSlideContentJson(lectureSlidePageDrafts, lectureSlideQuestionDrafts);
	const stringifyLectureSlideContentJson = () =>
		JSON.stringify(lectureSlideContentJsonDocument(), null, 2);
	const parseLectureSlideContentJson = (raw: string) =>
		parseLectureSlideContentJsonDocument(raw, lectureSlidePageDrafts);

	const applyLectureSlideContentJson = (content: LectureSlideContentJson) => {
		const updated = applyLectureSlideContentJsonDocument(
			content,
			lectureSlidePageDrafts,
			lectureSlideQuestionDrafts,
			nextLectureSlideQuestionDraftId
		);
		lectureSlidePageDrafts = updated.pages;
		lectureSlideQuestionDrafts = updated.questions;
	};

	const sortLectureSlideQuestionComparables = <T extends { slide_position: number }>(
		questions: T[]
	) => [...questions].sort((left, right) => left.slide_position - right.slide_position);

	const lectureSlideQuestionInputComparable = (question: api.LectureSlideQuestionInput) => ({
		mode: question.mode || 'complete',
		slide_position: question.slide_position,
		type: question.type || 'single_select',
		passing_criteria: question.passing_criteria || null,
		allow_skip: question.allow_skip || false,
		question_text: question.question_text.trim(),
		intro_text: (question.intro_text || '').trim(),
		options: question.options.map((option) => ({
			option_text: option.option_text.trim(),
			post_answer_text: (option.post_answer_text || '').trim(),
			correct: option.correct
		}))
	});

	const validateLectureSlideQuestionDrafts = (questions: LectureSlideQuestionDraft[]) => {
		const sortedQuestions = [...questions].sort((left, right) =>
			left.slide_position === right.slide_position
				? lectureSlideQuestionDraftSequence(left.client_id) -
					lectureSlideQuestionDraftSequence(right.client_id)
				: left.slide_position - right.slide_position
		);
		for (let index = 0; index < sortedQuestions.length; index += 1) {
			const question = sortedQuestions[index];
			if (question.mode !== 'marker') {
				const introPronunciationError = lecturePronunciationError(question.intro_text);
				if (introPronunciationError) {
					return `Question ${index + 1} intro: ${introPronunciationError}`;
				}
				for (let optionIndex = 0; optionIndex < question.options.length; optionIndex += 1) {
					const feedbackPronunciationError = lecturePronunciationError(
						question.options[optionIndex].post_answer_text
					);
					if (feedbackPronunciationError) {
						return `Question ${index + 1}, option ${optionIndex + 1} feedback: ${feedbackPronunciationError}`;
					}
				}
			}
			if (question.mode !== 'complete') {
				continue;
			}
			if (!question.question_text.trim()) {
				return `Question ${index + 1} needs question text.`;
			}
			if (question.type === 'open_ended') {
				if (!question.passing_criteria?.trim())
					return `Question ${index + 1} needs passing criteria.`;
				continue;
			}
			if (question.options.length < 1) {
				return `Question ${index + 1} needs at least one answer option.`;
			}
			const correctCount = question.options.filter((option) => option.correct).length;
			if (correctCount > 1) {
				return `Question ${index + 1} needs at most one correct answer.`;
			}
			for (let optionIndex = 0; optionIndex < question.options.length; optionIndex += 1) {
				if (!question.options[optionIndex].option_text.trim()) {
					return `Question ${index + 1}, option ${optionIndex + 1} needs answer text.`;
				}
			}
		}
		return null;
	};

	type LectureVideoSaveAffordances = {
		audioRegenerateHelperText: string;
		audioRegenerateButtonLabel: string;
		manifestRegenerateHelperText: string;
		manifestRegenerateButtonLabel: string;
		saveButtonLabel: string;
	};

	const deriveLectureVideoSaveAffordances = ({
		saveTriggersGeneration,
		audioRegenerationTriggered,
		audioRegenerateRequested,
		regenerateRequested
	}: {
		saveTriggersGeneration: boolean;
		audioRegenerationTriggered: boolean;
		audioRegenerateRequested: boolean;
		regenerateRequested: boolean;
	}): LectureVideoSaveAffordances => {
		const saveRegeneratesAudio = audioRegenerationTriggered || audioRegenerateRequested;
		return {
			audioRegenerateHelperText: audioRegenerationTriggered
				? 'Your changes will re-create narration clips when you save.'
				: 'Re-creates narration clips from the current manifest without generating a new manifest.',
			audioRegenerateButtonLabel: 'Regenerate audio',
			manifestRegenerateHelperText:
				'Re-runs knowledge check generation and then re-creates narration clips.',
			manifestRegenerateButtonLabel: 'Regenerate manifest & audio',
			saveButtonLabel: saveTriggersGeneration
				? 'Save & generate'
				: saveRegeneratesAudio
					? 'Save & regenerate audio'
					: regenerateRequested
						? 'Save & generate'
						: 'Save'
		};
	};

	// Flag indicating whether we should check for changes before navigating away.
	let checkForChanges = true;
	let advancedOptionsOpen = false;
	let assistantForm: HTMLFormElement;
	let deleteModal = false;
	$: assistant = data.assistant;
	$: groupArchived = !!data.class?.archived;
	$: preventEdits = !!assistant?.locked || groupArchived;
	$: canPublish = data.grants.canPublishAssistants;
	$: isClassPrivate = data.class?.private || false;
	let avatarFile: File | null = null;
	let avatarPreviewUrl = '';
	let removeAvatar = false;
	$: savedAvatarUrl = assistant ? api.assistantAvatarUrl(assistant) : '';
	$: displayedAvatarUrl = avatarPreviewUrl || (!removeAvatar ? savedAvatarUrl : '');
	$: avatarMaxSize = data.uploadInfo.assistant_avatar_max_size;
	$: avatarMaxSizeLabel = humanSize(avatarMaxSize);

	const revokeAvatarPreview = () => {
		if (avatarPreviewUrl.startsWith('blob:')) {
			URL.revokeObjectURL(avatarPreviewUrl);
		}
		avatarPreviewUrl = '';
	};

	const handleAvatarChange = (event: Event) => {
		const input = event.target as HTMLInputElement;
		const file = input.files?.[0] ?? null;
		input.value = '';
		if (!file) return;
		if (!['image/png', 'image/jpeg', 'image/gif', 'image/webp'].includes(file.type)) {
			sadToast('Avatar must be a PNG, JPEG, GIF, or WebP image.');
			return;
		}
		if (file.size > avatarMaxSize) {
			sadToast(`Avatar must be ${avatarMaxSizeLabel} or smaller.`);
			return;
		}
		revokeAvatarPreview();
		avatarFile = file;
		avatarPreviewUrl = URL.createObjectURL(file);
		removeAvatar = false;
	};

	const clearAvatar = () => {
		revokeAvatarPreview();
		avatarFile = null;
		removeAvatar = !!assistant?.avatar_url;
	};

	let assistantName = '';
	let hasSetAssistantName = false;
	$: if (assistant?.name !== undefined && assistant?.name !== null && !hasSetAssistantName) {
		assistantName = assistant.name;
		hasSetAssistantName = true;
	}
	let interactionMode: api.InteractionMode;
	$: if (
		assistant?.interaction_mode !== undefined &&
		assistant?.interaction_mode !== null &&
		interactionMode === undefined
	) {
		interactionMode = assistant.interaction_mode;
	}
	$: if (
		interactionMode === undefined &&
		(data.isCreating ||
			assistant?.interaction_mode === undefined ||
			assistant?.interaction_mode === null)
	) {
		interactionMode = 'chat';
	}
	$: isLectureVideoMode = interactionMode === 'lecture_video';
	$: isLectureSlideMode = interactionMode === 'lecture_slides';
	$: isLectureMode = isLectureVideoMode || isLectureSlideMode;
	$: isEditingLectureAssistant =
		!data.isCreating &&
		((assistant?.interaction_mode || null) === 'lecture_video' ||
			(assistant?.interaction_mode || null) === 'lecture_slides');
	$: isEditingLectureVideoAssistant =
		!data.isCreating && (assistant?.interaction_mode || null) === 'lecture_video';
	$: isEditingLectureSlideAssistant =
		!data.isCreating && (assistant?.interaction_mode || null) === 'lecture_slides';
	$: lectureVideoConfigLoadError = isEditingLectureVideoAssistant
		? (data.lectureVideoConfigLoadError ?? null)
		: null;
	$: lectureSlideConfigLoadError = isEditingLectureSlideAssistant
		? (data.lectureSlideConfigLoadError ?? null)
		: null;
	$: lectureSlideConfigReady =
		data.isCreating ||
		!isEditingLectureSlideAssistant ||
		data.lectureSlideConfig !== null ||
		lectureSlideConfigLoadError !== null;
	$: lectureVideoConfigLoadErrorMessage =
		lectureVideoConfigLoadError?.detail || 'Could not load lecture video configuration.';
	$: lectureSlideConfigLoadErrorMessage =
		lectureSlideConfigLoadError?.detail || 'Could not load lecture slide configuration.';

	const defaultLectureVideoPolicy: LectureVideoEditorPolicy = {
		show_mode_in_assistant_editor: false,
		can_select_mode_in_assistant_editor: false,
		message: null
	};
	let lectureVideoPolicy: LectureVideoEditorPolicy = defaultLectureVideoPolicy;
	$: lectureVideoPolicy = (data.lectureVideoPolicy ||
		defaultLectureVideoPolicy) as LectureVideoEditorPolicy;
	$: showLectureModeOption = lectureVideoPolicy.show_mode_in_assistant_editor;
	$: lectureModeSelectionDisabled = preventEdits || !data.isCreating;
	$: lectureModeTooltipText =
		lectureVideoPolicy.message || 'Lecture Video mode is not available for this class yet.';
	$: canUploadLectureVideo =
		!preventEdits && isLectureVideoMode && (data.isCreating || !!data.assistantId);
	$: canUploadLectureSlides =
		!preventEdits && isLectureSlideMode && (data.isCreating || !!data.assistantId);
	$: modelInteractionMode = isLectureMode ? 'chat' : interactionMode;
	let description = '';
	let hasSetDescription = false;
	$: if (
		assistant?.description !== undefined &&
		assistant?.description !== null &&
		!hasSetDescription
	) {
		description = assistant.description;
		hasSetDescription = true;
	}
	let instructions = '';
	let hasSetInstructions = false;
	$: if (
		assistant?.instructions !== undefined &&
		assistant?.instructions !== null &&
		!hasSetInstructions
	) {
		instructions = assistant.instructions;
		hasSetInstructions = true;
	}
	let notes = '';
	let hasSetNotes = false;
	$: if (assistant?.notes !== undefined && assistant?.notes !== null && !hasSetNotes) {
		notes = assistant.notes;
		hasSetNotes = true;
	}
	let currentLectureVideo: api.LectureVideoSummary | null =
		data.lectureVideoConfig?.lecture_video || null;
	let selectedLectureVideo: api.LectureVideoSummary | null = currentLectureVideo;
	let lectureVideoDraftIds = new SvelteSet<number>();
	let uploadingLectureVideo = false;
	let refreshingLectureVideoStatus = false;
	let canRefreshCurrentLectureVideoStatus = false;
	let currentLectureSlideDeck: api.LectureSlideSummary | null =
		data.lectureSlideConfig?.lecture_slide_deck || null;
	let selectedLectureSlideDeck: api.LectureSlideSummary | null = currentLectureSlideDeck;
	let lectureSlideDraftIds = new SvelteSet<number>();
	let uploadingLectureSlides = false;
	let uploadingLectureSlideContext = false;
	let lectureSlideContextUploadProgress = 0;
	let refreshingLectureSlideStatus = false;
	let canRefreshCurrentLectureSlideStatus = false;
	let lectureSlideEditorOpen = false;
	let selectedLectureSlidePosition = 0;
	let lectureSlideAdditionalContextFiles: api.LectureSlideAdditionalContextFileSummary[] = [
		...(currentLectureSlideDeck?.additional_context_files || [])
	];
	let lectureSlideAdditionalContextUploadedFiles: api.LectureSlideAdditionalContextFileSummary[] =
		[];
	let hasSetLectureSlideAdditionalContextFiles = false;
	let lectureSlideContextInstructionsModalOpen = false;
	let lectureSlideContextInstructionsFileId: number | null = null;
	const uploadedLectureSlideContextFileObjectIds = () =>
		new Set(lectureSlideAdditionalContextUploadedFiles.map((file) => file.file_object_id));
	const lectureSlideOpenAIInputFileMaxBytes = 50 * 1024 * 1024;
	const lectureSlideOpenAIInputFileMaxLabel = '50 MB';
	const lectureSlideAdditionalContextAccept = data.uploadInfo.fileTypes({ input_file: true });
	const lectureSlideAdditionalContextFileFilter = data.uploadInfo.getFileSupportFilter({
		input_file: true
	});
	let lectureSlidePageDrafts: LectureSlideContentDraft[] = [];
	let hasSetLectureSlidePageDrafts = false;
	let uploadingLectureSlideMedia = false;
	let lectureSlideMediaInput: HTMLInputElement;
	let lectureSlideMediaInsertIndex = 0;
	let lectureSlideMediaReplaceId: number | null = null;
	let lectureSlideUploadedMediaIds = new SvelteSet<number>();
	const lectureSlideMediaUploadTasks = new SvelteSet<Promise<void>>();
	let lectureSlideQuestionDrafts: LectureSlideQuestionDraft[] = [];
	let selectedLectureSlideQuestionClientId: string | null = null;
	let hasSetLectureSlideQuestionDrafts = false;
	let lectureSlideContentJson = '';
	let lectureSlideContentJsonDirty = false;
	let lectureSlideContentJsonEditing = false;
	let lectureSlideContentJsonError = '';
	let hasSetLectureSlideContentJson = false;
	const validateLectureSlideContentJsonDraft = (event: Event) => {
		lectureSlideContentJson = (event.currentTarget as HTMLTextAreaElement).value;
		lectureSlideContentJsonDirty = true;
		const parsedContent = parseLectureSlideContentJson(lectureSlideContentJson);
		if (!parsedContent.content || parsedContent.error) {
			lectureSlideContentJsonError =
				parsedContent.error || 'Lecture slide content JSON is invalid.';
			return;
		}
		lectureSlideContentJsonError = '';
	};
	const finishEditingLectureSlideContentJson = () => {
		lectureSlideContentJsonEditing = false;
		if (lectureSlideContentJsonError) {
			return;
		}
		const parsedContent = parseLectureSlideContentJson(lectureSlideContentJson);
		if (!parsedContent.content || parsedContent.error) {
			lectureSlideContentJsonError =
				parsedContent.error || 'Lecture slide content JSON is invalid.';
			return;
		}
		if (
			JSON.stringify(parsedContent.content) !== JSON.stringify(lectureSlideContentJsonDocument())
		) {
			applyLectureSlideContentJson(parsedContent.content);
		}
		lectureSlideContentJsonDirty = false;
		lectureSlideContentJson = stringifyLectureSlideContentJson();
	};
	let slideGenerationPrompt =
		data.lectureSlideConfig?.generation_prompt || lectureSlideDefaultGenerationPrompt;
	let hasSetSlideGenerationPrompt = false;
	let slideNarrationPrompt =
		data.lectureSlideConfig?.narration_prompt || lectureSlideDefaultNarrationPrompt;
	let hasSetSlideNarrationPrompt = false;
	let regenerateSlideNarrationRequested = false;
	let regenerateSlideQuestionsRequested = false;
	let regenerateSlideAudioRequested = false;
	let lectureVideoManifestJson = '';
	let lectureVideoChatUnavailable = false;
	let hasSetLectureVideoManifest = false;
	let generationPrompt = '';
	let hasSetGenerationPrompt = false;
	let videoDescriptionDurationMs =
		data.lectureVideoConfig?.video_description_duration_ms ?? DEFAULT_VIDEO_DESCRIPTION_DURATION_MS;
	let hasSetVideoDescriptionDuration = false;
	let canGenerateLectureVideoManifest =
		data.lectureLessonEditorConfig?.can_generate_manifest ?? false;

	$: canGenerateLectureVideoManifest =
		data.lectureLessonEditorConfig?.can_generate_manifest ?? false;

	const effectiveOverwriteManifest = (storedOverwriteManifest?: boolean | null) =>
		canGenerateLectureVideoManifest ? (storedOverwriteManifest ?? false) : true;
	let overwriteManifest = effectiveOverwriteManifest(data.lectureVideoConfig?.overwrite_manifest);
	let hasSetOverwriteManifest = false;
	let regenerateRequested = false;
	let regenerateAudioRequested = false;
	let currentVoiceId = data.lectureVideoConfig?.voice_id || data.lectureSlideConfig?.voice_id || '';
	let voiceId = '';
	let hasSetVoiceId = false;
	let validatingVoiceId = false;
	let voiceSampleText = '';
	let voiceSampleAudioSrc = '';
	let voiceValidationError = '';
	let lastValidatedVoiceId = '';
	let voiceRequiresValidation = false;
	type ElevenLabsComponent = 'narration' | 'knowledge_check' | 'live_chat';
	const initialElevenLabsConfig = configForAssistant(data.assistant);
	let narrationProfile = initialElevenLabsConfig.narration;
	let knowledgeCheckProfile = initialElevenLabsConfig.knowledge_check;
	let liveChatProfile = initialElevenLabsConfig.live_chat;
	const currentElevenLabsConfig = (): api.ElevenLabsConfig => ({
		version: 1,
		narration: { ...narrationProfile },
		knowledge_check: { ...knowledgeCheckProfile },
		live_chat: { ...liveChatProfile }
	});
	const profileForComponent = (component: ElevenLabsComponent) =>
		component === 'narration'
			? narrationProfile
			: component === 'knowledge_check'
				? knowledgeCheckProfile
				: liveChatProfile;
	let validatingVoiceComponent: ElevenLabsComponent | null = null;
	let componentVoiceSamples: Record<
		ElevenLabsComponent,
		{ text: string; audioSrc: string; error: string; profileKey: string }
	> = {
		narration: { text: '', audioSrc: '', error: '', profileKey: '' },
		knowledge_check: { text: '', audioSrc: '', error: '', profileKey: '' },
		live_chat: { text: '', audioSrc: '', error: '', profileKey: '' }
	};
	const currentComponentVoiceSample = (
		sample: (typeof componentVoiceSamples)[ElevenLabsComponent],
		profile: api.ElevenLabsTTSProfile
	) => {
		return sample.profileKey === JSON.stringify(profile)
			? sample
			: { text: '', audioSrc: '', error: '', profileKey: '' };
	};
	let voiceSampleCache: Record<string, { text: string; audioSrc: string }> = {};
	const voiceSampleCacheKey = (voiceId: string, profile = liveChatProfile) =>
		JSON.stringify({
			voice_id: voiceId,
			profile
		});
	const revokeVoiceSampleAudioSrc = (audioSrc: string) => {
		if (audioSrc.startsWith('blob:')) {
			URL.revokeObjectURL(audioSrc);
		}
	};
	const voiceIdFromSampleCacheKey = (cacheKey: string) => {
		try {
			const parsed = JSON.parse(cacheKey);
			return typeof parsed.voice_id === 'string' ? parsed.voice_id : null;
		} catch {
			return null;
		}
	};
	const setVoiceSampleCacheEntry = (cacheKey: string, text: string, audioSrc: string) => {
		const existing = voiceSampleCache[cacheKey];
		if (existing && existing.audioSrc !== audioSrc) {
			revokeVoiceSampleAudioSrc(existing.audioSrc);
		}
		const voiceId = voiceIdFromSampleCacheKey(cacheKey);
		const nextCache = { ...voiceSampleCache, [cacheKey]: { text, audioSrc } };
		if (voiceId !== null) {
			for (const [candidateKey, sample] of Object.entries(voiceSampleCache)) {
				if (candidateKey !== cacheKey && voiceIdFromSampleCacheKey(candidateKey) === voiceId) {
					revokeVoiceSampleAudioSrc(sample.audioSrc);
					delete nextCache[candidateKey];
				}
			}
		}
		voiceSampleCache = nextCache;
	};
	onDestroy(() => {
		for (const sample of Object.values(voiceSampleCache)) {
			revokeVoiceSampleAudioSrc(sample.audioSrc);
		}
		for (const sample of Object.values(componentVoiceSamples)) {
			revokeVoiceSampleAudioSrc(sample.audioSrc);
		}
		revokeAvatarPreview();
	});
	let currentLectureVideoManifestNormalized = '';
	const decodeHtmlEntities = (value: string) => {
		if (!browser) {
			return value;
		}

		return value.replace(/&(?:#\d+|#x[\da-f]+|[a-z]+);/gi, (entity) => {
			const textarea = document.createElement('textarea');
			textarea.innerHTML = entity;
			return textarea.value;
		});
	};

	const editorLectureVideoManifest = (manifest: Record<string, unknown> | null | undefined) => {
		return {
			...DEFAULT_LECTURE_VIDEO_MANIFEST,
			...((manifest || {}) as Record<string, unknown>)
		};
	};

	const stringifyLectureVideoManifest = (manifest: Record<string, unknown> | null | undefined) =>
		JSON.stringify(editorLectureVideoManifest(manifest), null, 2);

	const normalizeLectureVideoManifestForCompare = (value: string) => {
		try {
			return JSON.stringify(JSON.parse(value));
		} catch {
			return value.trim();
		}
	};

	const lectureVideoChatUnavailableForManifest = (manifest: unknown) => {
		if (!manifest || typeof manifest !== 'object') {
			return null;
		}

		const candidate = manifest as Partial<LectureVideoManifestInput>;
		const hasWordLevelTranscription =
			Array.isArray(candidate.word_level_transcription) &&
			candidate.word_level_transcription.length > 0;

		if (candidate.version === 1) {
			return true;
		}
		if (candidate.version === 2 || candidate.version === 3 || candidate.version === 4) {
			return !hasWordLevelTranscription;
		}
		if (candidate.word_level_transcription !== undefined) {
			return !hasWordLevelTranscription;
		}

		return null;
	};

	const isValidLectureVideoInterval = (start: unknown, end: unknown) =>
		typeof start === 'number' &&
		Number.isFinite(start) &&
		start >= 0 &&
		typeof end === 'number' &&
		Number.isFinite(end) &&
		end >= start;

	// Keep this client-side validation aligned with pingpong/schemas.py:
	// LectureVideoManifestV1, LectureVideoManifestQuestionV1, and LectureVideoManifestOptionV1.
	const parseLectureVideoManifest = (
		raw: string
	): { manifest: api.LectureVideoManifest | null; error: string | null } => {
		let parsed: unknown;
		try {
			parsed = JSON.parse(raw);
		} catch {
			return { manifest: null, error: 'Lecture video manifest must be valid JSON.' };
		}

		if (!parsed || typeof parsed !== 'object') {
			return { manifest: null, error: 'Lecture video manifest must be a JSON object.' };
		}

		const candidate = parsed as Partial<LectureVideoManifestInput>;
		if (
			candidate.version !== undefined &&
			candidate.version !== 1 &&
			candidate.version !== 2 &&
			candidate.version !== 3 &&
			candidate.version !== 4
		) {
			return {
				manifest: null,
				error: 'Lecture video manifest version must be 1, 2, 3, or 4.'
			};
		}
		if (!Array.isArray(candidate.questions) || candidate.questions.length < 1) {
			return {
				manifest: null,
				error: 'Lecture video manifest must include at least one question.'
			};
		}

		for (let index = 0; index < candidate.questions.length; index += 1) {
			const question = candidate.questions[index];
			if (!question || typeof question !== 'object') {
				return { manifest: null, error: `Question ${index + 1} is invalid.` };
			}
			if (
				typeof question.type !== 'string' ||
				!SUPPORTED_LECTURE_VIDEO_QUESTION_TYPES.has(question.type as api.LectureVideoQuestionType)
			) {
				return {
					manifest: null,
					error: `Question ${index + 1} must use a supported type (single_select or open_ended).`
				};
			}
			if (typeof question.question_text !== 'string' || question.question_text.length < 1) {
				return {
					manifest: null,
					error: `Question ${index + 1} must include a non-empty question_text.`
				};
			}
			if (typeof question.intro_text !== 'string') {
				return {
					manifest: null,
					error: `Question ${index + 1} must include intro_text.`
				};
			}
			const introPronunciationError = lecturePronunciationError(question.intro_text);
			if (introPronunciationError) {
				return {
					manifest: null,
					error: `Question ${index + 1} intro: ${introPronunciationError}`
				};
			}
			if (
				typeof question.stop_offset_ms !== 'number' ||
				!Number.isFinite(question.stop_offset_ms) ||
				question.stop_offset_ms < 0
			) {
				return {
					manifest: null,
					error: `Question ${index + 1} must have a non-negative stop_offset_ms.`
				};
			}
			if (question.type === 'open_ended') {
				if (candidate.version === 1)
					return {
						manifest: null,
						error: `Question ${index + 1} is open-ended, which needs lesson chat. Use manifest version 2 or later.`
					};
				if (
					typeof question.passing_criteria !== 'string' ||
					!question.passing_criteria.trim() ||
					question.options?.length
				)
					return {
						manifest: null,
						error: `Question ${index + 1} needs passing criteria and no answer options.`
					};
				continue;
			}
			if (!Array.isArray(question.options) || question.options.length < 1) {
				return {
					manifest: null,
					error: `Question ${index + 1} must include at least one option.`
				};
			}

			let correctCount = 0;
			for (let optionIndex = 0; optionIndex < question.options.length; optionIndex += 1) {
				const option = question.options[optionIndex];
				if (!option || typeof option !== 'object') {
					return {
						manifest: null,
						error: `Question ${index + 1}, option ${optionIndex + 1} is invalid.`
					};
				}
				if (typeof option.option_text !== 'string' || option.option_text.length < 1) {
					return {
						manifest: null,
						error: `Question ${index + 1}, option ${optionIndex + 1} must include a non-empty option_text.`
					};
				}
				if (typeof option.post_answer_text !== 'string') {
					return {
						manifest: null,
						error: `Question ${index + 1}, option ${optionIndex + 1} must include post_answer_text.`
					};
				}
				const feedbackPronunciationError = lecturePronunciationError(option.post_answer_text);
				if (feedbackPronunciationError) {
					return {
						manifest: null,
						error: `Question ${index + 1}, option ${optionIndex + 1} feedback: ${feedbackPronunciationError}`
					};
				}
				if (
					typeof option.continue_offset_ms !== 'number' ||
					!Number.isFinite(option.continue_offset_ms) ||
					option.continue_offset_ms < 0
				) {
					return {
						manifest: null,
						error: `Question ${index + 1}, option ${optionIndex + 1} must have a non-negative continue_offset_ms.`
					};
				}
				if (option.correct === true) {
					correctCount += 1;
				}
			}
			if (question.type === 'single_select' && correctCount > 1) {
				return {
					manifest: null,
					error: `Question ${index + 1} must have at most one correct option.`
				};
			}
		}

		const questions = candidate.questions.map((question) => ({
			type: question.type as api.LectureVideoQuestionType,
			passing_criteria: question.passing_criteria || null,
			allow_skip: question.allow_skip || false,
			question_text: question.question_text,
			intro_text: question.intro_text,
			stop_offset_ms: question.stop_offset_ms,
			options: (question.options ?? []).map((option) => ({
				option_text: option.option_text,
				post_answer_text: option.post_answer_text,
				continue_offset_ms: option.continue_offset_ms,
				correct: option.correct
			}))
		})) satisfies api.LectureVideoManifestQuestion[];

		const hasWordLevelTranscription = candidate.word_level_transcription !== undefined;
		const hasV3TranscriptShape =
			Array.isArray(candidate.word_level_transcription) &&
			candidate.word_level_transcription.some(
				(word) =>
					word && typeof word === 'object' && 'start_offset_ms' in word && 'end_offset_ms' in word
			);
		const shouldUseV3Manifest =
			candidate.version === 3 ||
			(candidate.version === undefined &&
				(candidate.video_descriptions !== undefined || hasV3TranscriptShape));
		const shouldUseV4Manifest =
			candidate.version === 4 ||
			(candidate.version === undefined &&
				(candidate.summary_checkpoints !== undefined || candidate.moment_contexts !== undefined));
		const shouldUseV2Manifest = candidate.version === 2 || hasWordLevelTranscription;

		if (shouldUseV4Manifest) {
			if (
				!Array.isArray(candidate.word_level_transcription) ||
				candidate.word_level_transcription.length < 1
			) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 4 must include non-empty word_level_transcription.'
				};
			}
			if (
				!Array.isArray(candidate.summary_checkpoints) ||
				candidate.summary_checkpoints.length < 1
			) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 4 must include non-empty summary_checkpoints.'
				};
			}
			if (!Array.isArray(candidate.moment_contexts) || candidate.moment_contexts.length < 1) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 4 must include non-empty moment_contexts.'
				};
			}

			for (let index = 0; index < candidate.word_level_transcription.length; index += 1) {
				const word = candidate.word_level_transcription[index];
				if (
					!word ||
					typeof word !== 'object' ||
					typeof word.id !== 'string' ||
					word.id.length < 1 ||
					typeof word.word !== 'string' ||
					word.word.length < 1 ||
					!isValidLectureVideoInterval(word.start_offset_ms, word.end_offset_ms)
				) {
					return {
						manifest: null,
						error: `word_level_transcription entry ${index + 1} is invalid.`
					};
				}
			}

			for (let index = 0; index < candidate.summary_checkpoints.length; index += 1) {
				const checkpoint = candidate.summary_checkpoints[index];
				if (
					!checkpoint ||
					typeof checkpoint !== 'object' ||
					typeof checkpoint.summary !== 'string' ||
					checkpoint.summary.trim().length < 1 ||
					typeof checkpoint.end_offset_ms !== 'number' ||
					!Number.isFinite(checkpoint.end_offset_ms) ||
					checkpoint.end_offset_ms < 0
				) {
					return {
						manifest: null,
						error: `summary_checkpoints entry ${index + 1} is invalid.`
					};
				}
			}

			for (let index = 0; index < candidate.moment_contexts.length; index += 1) {
				const moment = candidate.moment_contexts[index];
				if (
					!moment ||
					typeof moment !== 'object' ||
					typeof moment.before !== 'string' ||
					moment.before.trim().length < 1 ||
					typeof moment.at !== 'string' ||
					moment.at.trim().length < 1 ||
					typeof moment.after !== 'string' ||
					moment.after.trim().length < 1 ||
					!isValidLectureVideoInterval(moment.start_offset_ms, moment.end_offset_ms) ||
					typeof moment.center_offset_ms !== 'number' ||
					!Number.isFinite(moment.center_offset_ms) ||
					moment.center_offset_ms < moment.start_offset_ms ||
					moment.center_offset_ms > moment.end_offset_ms
				) {
					return {
						manifest: null,
						error: `moment_contexts entry ${index + 1} is invalid.`
					};
				}
			}

			const wordLevelTranscription = candidate.word_level_transcription.map((word) => ({
				id: word.id,
				word: word.word,
				start_offset_ms: word.start_offset_ms as number,
				end_offset_ms: word.end_offset_ms as number
			})) satisfies api.LectureVideoManifestWordV3[];
			const manifest = {
				version: 4,
				questions,
				word_level_transcription: wordLevelTranscription,
				summary_checkpoints: candidate.summary_checkpoints.map((checkpoint) => ({
					end_offset_ms: checkpoint.end_offset_ms,
					summary: checkpoint.summary.trim()
				})),
				moment_contexts: candidate.moment_contexts.map((moment) => ({
					center_offset_ms: moment.center_offset_ms,
					start_offset_ms: moment.start_offset_ms,
					end_offset_ms: moment.end_offset_ms,
					before: moment.before.trim(),
					at: moment.at.trim(),
					after: moment.after.trim()
				}))
			} satisfies api.LectureVideoManifestV4;

			return {
				manifest,
				error: null
			};
		}

		if (shouldUseV3Manifest) {
			if (
				!Array.isArray(candidate.word_level_transcription) ||
				candidate.word_level_transcription.length < 1
			) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 3 must include non-empty word_level_transcription.'
				};
			}
			if (!Array.isArray(candidate.video_descriptions) || candidate.video_descriptions.length < 1) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 3 must include non-empty video_descriptions.'
				};
			}

			for (let index = 0; index < candidate.word_level_transcription.length; index += 1) {
				const word = candidate.word_level_transcription[index];
				if (
					!word ||
					typeof word !== 'object' ||
					typeof word.id !== 'string' ||
					word.id.length < 1 ||
					typeof word.word !== 'string' ||
					word.word.length < 1 ||
					!isValidLectureVideoInterval(word.start_offset_ms, word.end_offset_ms)
				) {
					return {
						manifest: null,
						error: `word_level_transcription entry ${index + 1} is invalid.`
					};
				}
			}

			for (let index = 0; index < candidate.video_descriptions.length; index += 1) {
				const description = candidate.video_descriptions[index];
				if (
					!description ||
					typeof description !== 'object' ||
					typeof description.description !== 'string' ||
					description.description.length < 1 ||
					!isValidLectureVideoInterval(description.start_offset_ms, description.end_offset_ms)
				) {
					return {
						manifest: null,
						error: `video_descriptions entry ${index + 1} is invalid.`
					};
				}
			}

			const wordLevelTranscription = candidate.word_level_transcription.map((word) => ({
				id: word.id,
				word: word.word,
				start_offset_ms: word.start_offset_ms as number,
				end_offset_ms: word.end_offset_ms as number
			})) satisfies api.LectureVideoManifestWordV3[];
			const videoDescriptions = candidate.video_descriptions.map((description) => ({
				start_offset_ms: description.start_offset_ms,
				end_offset_ms: description.end_offset_ms,
				description: description.description
			})) satisfies api.LectureVideoManifestVideoDescriptionV3[];
			const manifest = {
				version: 3,
				questions,
				word_level_transcription: wordLevelTranscription,
				video_descriptions: videoDescriptions
			} satisfies api.LectureVideoManifestV3;

			return {
				manifest,
				error: null
			};
		}

		if (shouldUseV2Manifest) {
			if (
				!Array.isArray(candidate.word_level_transcription) ||
				candidate.word_level_transcription.length < 1
			) {
				return {
					manifest: null,
					error: 'Lecture video manifest version 2 must include non-empty word_level_transcription.'
				};
			}

			for (let index = 0; index < candidate.word_level_transcription.length; index += 1) {
				const word = candidate.word_level_transcription[index];
				if (
					!word ||
					typeof word !== 'object' ||
					typeof word.id !== 'string' ||
					word.id.length < 1 ||
					typeof word.word !== 'string' ||
					word.word.length < 1 ||
					!isValidLectureVideoInterval(word.start, word.end)
				) {
					return {
						manifest: null,
						error: `word_level_transcription entry ${index + 1} is invalid.`
					};
				}
			}

			return {
				manifest: {
					version: 2,
					questions: candidate.questions,
					word_level_transcription: candidate.word_level_transcription
				} as api.LectureVideoManifest,
				error: null
			};
		}

		return {
			manifest: {
				version: 1,
				questions: candidate.questions
			} as unknown as api.LectureVideoManifest,
			error: null
		};
	};

	$: if (!hasSetLectureVideoManifest && !lectureVideoConfigLoadError) {
		lectureVideoManifestJson = stringifyLectureVideoManifest(
			data.lectureVideoConfig?.lecture_video_manifest
		);
		hasSetLectureVideoManifest = true;
	}
	$: if (!hasSetGenerationPrompt && !lectureVideoConfigLoadError) {
		generationPrompt =
			data.lectureVideoConfig?.generation_prompt || lectureVideoDefaultGenerationPrompt;
		hasSetGenerationPrompt = true;
	}
	$: if (!hasSetVideoDescriptionDuration && !lectureVideoConfigLoadError) {
		videoDescriptionDurationMs =
			data.lectureVideoConfig?.video_description_duration_ms ??
			DEFAULT_VIDEO_DESCRIPTION_DURATION_MS;
		hasSetVideoDescriptionDuration = true;
	}
	$: if (!hasSetOverwriteManifest && !lectureVideoConfigLoadError) {
		overwriteManifest = effectiveOverwriteManifest(data.lectureVideoConfig?.overwrite_manifest);
		hasSetOverwriteManifest = true;
	}
	$: currentLectureVideoManifestNormalized = normalizeLectureVideoManifestForCompare(
		stringifyLectureVideoManifest(data.lectureVideoConfig?.lecture_video_manifest)
	);
	$: originalGenerationPrompt =
		data.lectureVideoConfig?.generation_prompt || lectureVideoDefaultGenerationPrompt;
	$: originalVideoDescriptionDurationMs =
		data.lectureVideoConfig?.video_description_duration_ms ?? DEFAULT_VIDEO_DESCRIPTION_DURATION_MS;
	$: generationPromptEdited =
		canGenerateLectureVideoManifest && generationPrompt !== lectureVideoDefaultGenerationPrompt;
	$: generationPromptForSave = generationPromptEdited ? generationPrompt : null;
	$: manifestGenerationStatus = data.lectureVideoConfig?.manifest_generation_status ?? null;
	$: originalOverwriteManifest = effectiveOverwriteManifest(
		data.lectureVideoConfig?.overwrite_manifest
	);
	$: manifestGenerationInFlight =
		manifestGenerationStatus?.state === 'queued' || manifestGenerationStatus?.state === 'running';
	$: lastManifestRunFailed = manifestGenerationStatus?.state === 'failed';
	$: lectureVideoManifestChanged =
		overwriteManifest &&
		normalizeLectureVideoManifestForCompare(lectureVideoManifestJson) !==
			currentLectureVideoManifestNormalized;
	$: lectureVideoIdChanged =
		(selectedLectureVideo?.id ?? null) !== (currentLectureVideo?.id ?? null);
	$: lectureVideoVoiceChanged = voiceId.trim() !== currentVoiceId.trim();
	$: savedElevenLabsConfig = configForAssistant(assistant);
	$: narrationProfileChanged =
		JSON.stringify(narrationProfile) !== JSON.stringify(savedElevenLabsConfig.narration);
	$: knowledgeCheckProfileChanged =
		JSON.stringify(knowledgeCheckProfile) !== JSON.stringify(savedElevenLabsConfig.knowledge_check);
	$: liveChatProfileChanged =
		JSON.stringify(liveChatProfile) !== JSON.stringify(savedElevenLabsConfig.live_chat);
	$: generationPromptChanged =
		canGenerateLectureVideoManifest && generationPrompt !== originalGenerationPrompt;
	$: videoDescriptionDurationChanged =
		canGenerateLectureVideoManifest &&
		videoDescriptionDurationMs !== originalVideoDescriptionDurationMs;
	$: lectureVideoGenerationTriggeredByFormChanges =
		isLectureVideoMode &&
		canGenerateLectureVideoManifest &&
		!overwriteManifest &&
		(originalOverwriteManifest ||
			lectureVideoIdChanged ||
			generationPromptChanged ||
			videoDescriptionDurationChanged ||
			lastManifestRunFailed ||
			!data.lectureVideoConfig?.lecture_video_manifest);
	$: lectureVideoAudioTriggeredByFormChanges =
		isLectureVideoMode &&
		!data.isCreating &&
		!lectureVideoGenerationTriggeredByFormChanges &&
		(lectureVideoVoiceChanged ||
			knowledgeCheckProfileChanged ||
			(overwriteManifest && lectureVideoManifestChanged));
	$: canRegenerateLectureVideo = isLectureVideoMode && !data.isCreating;
	$: if (!canRegenerateLectureVideo && regenerateRequested) {
		regenerateRequested = false;
	}
	$: if (!canRegenerateLectureVideo && regenerateAudioRequested) {
		regenerateAudioRequested = false;
	}
	$: if (overwriteManifest && regenerateRequested) {
		regenerateRequested = false;
	}
	$: if (regenerateRequested && regenerateAudioRequested) {
		regenerateAudioRequested = false;
	}
	$: if (lectureVideoGenerationTriggeredByFormChanges && regenerateAudioRequested) {
		regenerateAudioRequested = false;
	}
	$: lectureVideoManifestRegenerateButtonPressed =
		regenerateRequested || lectureVideoGenerationTriggeredByFormChanges;
	$: lectureVideoAudioRegenerateButtonPressed =
		regenerateAudioRequested || lectureVideoAudioTriggeredByFormChanges;
	$: lectureVideoSaveTriggersGeneration =
		isLectureVideoMode &&
		canGenerateLectureVideoManifest &&
		!overwriteManifest &&
		(regenerateRequested || lectureVideoGenerationTriggeredByFormChanges);
	$: lectureVideoSaveAffordances = deriveLectureVideoSaveAffordances({
		saveTriggersGeneration: isLectureVideoMode && lectureVideoSaveTriggersGeneration,
		audioRegenerationTriggered: lectureVideoAudioTriggeredByFormChanges,
		audioRegenerateRequested: regenerateAudioRequested,
		regenerateRequested
	});
	$: lectureVideoAudioRegenerateHelperText = lectureVideoSaveAffordances.audioRegenerateHelperText;
	$: lectureVideoAudioRegenerateButtonLabel =
		lectureVideoSaveAffordances.audioRegenerateButtonLabel;
	$: lectureVideoManifestRegenerateHelperText =
		lectureVideoSaveAffordances.manifestRegenerateHelperText;
	$: lectureVideoManifestRegenerateButtonLabel =
		lectureVideoSaveAffordances.manifestRegenerateButtonLabel;
	$: lectureSlideSaveTriggersProcessing =
		isLectureSlideMode &&
		(data.isCreating ||
			lectureSlideDeckIdChanged ||
			lectureSlidePagesChanged ||
			lectureSlideQuestionsChanged ||
			lectureSlideAdditionalContextFilesChanged ||
			lectureSlideVoiceChanged ||
			narrationProfileChanged ||
			knowledgeCheckProfileChanged ||
			liveChatProfileChanged ||
			slideGenerationPromptChanged ||
			slideNarrationPromptChanged ||
			regenerateSlideNarrationRequested ||
			regenerateSlideQuestionsRequested ||
			regenerateSlideAudioRequested);
	$: lectureSlideProcessingTriggers = deriveLectureSlideProcessingTriggers({
		isLectureSlideMode,
		isCreating: data.isCreating,
		deckIdChanged: lectureSlideDeckIdChanged,
		structureChanged: lectureSlideStructureChanged,
		narrationPromptChanged: slideNarrationPromptChanged,
		additionalContextFilesChanged: lectureSlideAdditionalContextFilesChanged,
		notesChanged: lectureSlideNotesChanged,
		narrationChanged: lectureSlideNarrationChanged,
		generationPromptChanged: slideGenerationPromptChanged,
		questionDraftsRequireGeneration: lectureSlideQuestionDraftsRequireGeneration,
		voiceChanged: lectureSlideVoiceChanged,
		completeQuestionsChanged: lectureSlideCompleteQuestionsChanged
	});
	$: lectureSlideFullProcessingTriggeredByFormChanges = lectureSlideProcessingTriggers.full;
	$: lectureSlideNarrationTriggeredByFormChanges = lectureSlideProcessingTriggers.narration;
	$: lectureSlideQuestionsTriggeredByFormChanges = lectureSlideProcessingTriggers.questions;
	$: lectureSlideAudioTriggeredByFormChanges =
		lectureSlideProcessingTriggers.audio || narrationProfileChanged || knowledgeCheckProfileChanged;
	$: if (
		(lectureSlideNarrationTriggeredByFormChanges ||
			lectureSlideFullProcessingTriggeredByFormChanges) &&
		regenerateSlideAudioRequested
	) {
		regenerateSlideAudioRequested = false;
	}
	$: lectureSlideAudioRegenerateButtonPressed =
		regenerateSlideAudioRequested || lectureSlideAudioTriggeredByFormChanges;
	$: lectureSlideNarrationRegenerateButtonPressed =
		regenerateSlideNarrationRequested || lectureSlideNarrationTriggeredByFormChanges;
	$: lectureSlideQuestionsRegenerateButtonPressed =
		regenerateSlideQuestionsRequested || lectureSlideQuestionsTriggeredByFormChanges;
	$: saveButtonLabel = isLectureSlideMode
		? lectureSlideSaveTriggersProcessing
			? 'Save & generate'
			: 'Save'
		: lectureVideoSaveAffordances.saveButtonLabel;
	$: lectureVideoChatUnavailable = (() => {
		try {
			const manifestState = lectureVideoChatUnavailableForManifest(
				JSON.parse(lectureVideoManifestJson)
			);
			if (manifestState !== null) {
				return manifestState;
			}
		} catch {
			// Fall back to persisted availability when the draft is not valid JSON yet.
		}

		return data.lectureVideoConfig?.lecture_video_chat_available === false;
	})();
	$: if (!hasSetVoiceId && !lectureVideoConfigLoadError) {
		voiceId = currentVoiceId;
		hasSetVoiceId = true;
	}
	$: {
		const trimmed = voiceId.trim();
		const cached =
			voiceSampleCache[
				voiceSampleCacheKey(trimmed, isLectureSlideMode ? narrationProfile : knowledgeCheckProfile)
			];
		if (cached) {
			voiceSampleAudioSrc = cached.audioSrc;
			voiceSampleText = cached.text;
			voiceValidationError = '';
		} else {
			voiceSampleAudioSrc = '';
			voiceSampleText = '';
			voiceValidationError = '';
		}
	}
	$: voiceRequiresValidation =
		isLectureMode &&
		voiceId.trim().length > 0 &&
		voiceId.trim() !== currentVoiceId.trim() &&
		voiceId.trim() !== lastValidatedVoiceId;
	$: if (!hasSetLectureSlidePageDrafts && lectureSlideConfigReady && !lectureSlideConfigLoadError) {
		lectureSlidePageDrafts = lectureSlidePagesToDrafts(
			data.lectureSlideConfig?.pages || [],
			currentLectureSlideDeck?.slide_count || 0
		);
		hasSetLectureSlidePageDrafts = true;
	}
	$: if (
		!hasSetLectureSlideQuestionDrafts &&
		lectureSlideConfigReady &&
		!lectureSlideConfigLoadError
	) {
		hydrateLectureSlideQuestionDrafts(
			currentLectureSlideQuestionDraftInputs(data.lectureSlideConfig)
		);
	}
	$: if (
		hasSetLectureSlidePageDrafts &&
		hasSetLectureSlideQuestionDrafts &&
		!lectureSlideContentJsonEditing &&
		!lectureSlideContentJsonDirty
	) {
		// Keep draft dependencies visible to Svelte's legacy reactivity analysis.
		lectureSlideContentJson = JSON.stringify(
			buildLectureSlideContentJson(lectureSlidePageDrafts, lectureSlideQuestionDrafts),
			null,
			2
		);
		hasSetLectureSlideContentJson = true;
	}

	$: if (
		!hasSetLectureSlideAdditionalContextFiles &&
		lectureSlideConfigReady &&
		!lectureSlideConfigLoadError
	) {
		lectureSlideAdditionalContextFiles = [
			...(currentLectureSlideDeck?.additional_context_files || [])
		];
		hasSetLectureSlideAdditionalContextFiles = true;
	}
	$: if (!hasSetSlideGenerationPrompt && lectureSlideConfigReady && !lectureSlideConfigLoadError) {
		slideGenerationPrompt =
			data.lectureSlideConfig?.generation_prompt || lectureSlideDefaultGenerationPrompt;
		hasSetSlideGenerationPrompt = true;
	}
	$: if (!hasSetSlideNarrationPrompt && lectureSlideConfigReady && !lectureSlideConfigLoadError) {
		slideNarrationPrompt =
			data.lectureSlideConfig?.narration_prompt || lectureSlideDefaultNarrationPrompt;
		hasSetSlideNarrationPrompt = true;
	}
	$: lectureSlidePages = [...lectureSlidePageDrafts].sort(
		(left, right) => left.position - right.position
	);
	$: if (
		lectureSlidePages.length > 0 &&
		!lectureSlidePages.some((page) => page.position === selectedLectureSlidePosition)
	) {
		selectedLectureSlidePosition = lectureSlidePages[0].position;
	}
	$: selectedLectureSlidePage =
		lectureSlidePages.find((page) => page.position === selectedLectureSlidePosition) ||
		lectureSlidePages[0] ||
		null;
	$: currentLectureSlidePagesNormalized = JSON.stringify(
		(data.lectureSlideConfig?.pages || []).map((page) => ({
			position: page.position,
			content_kind: page.content_kind || 'slide',
			video_muted: page.video_muted ?? false,
			source_page_number: page.source_page_number ?? page.position,
			media_stored_object_id: page.media_stored_object_id ?? null,
			user_notes: page.user_notes || '',
			narration_text:
				(page.content_kind || 'slide') === 'video' && !page.video_muted
					? ''
					: page.narration_text || ''
		}))
	);
	$: currentLectureSlideStructureNormalized = JSON.stringify(
		(data.lectureSlideConfig?.pages || []).map((page) => ({
			position: page.position,
			content_kind: page.content_kind || 'slide',
			video_muted: page.video_muted ?? false,
			source_page_number:
				(page.content_kind || 'slide') === 'slide'
					? (page.source_page_number ?? page.position)
					: null,
			media_stored_object_id: page.media_stored_object_id ?? null
		}))
	);
	$: lectureSlideStructureNormalized = JSON.stringify(
		lectureSlidePageDrafts.map((page) => ({
			position: page.position,
			content_kind: page.content_kind,
			video_muted: page.video_muted ?? false,
			source_page_number:
				page.content_kind === 'slide' ? (page.source_page_number ?? page.position) : null,
			media_stored_object_id: page.media_stored_object_id ?? null
		}))
	);

	$: lectureSlideStructureChanged =
		hasSetLectureSlidePageDrafts &&
		lectureSlideStructureNormalized !== currentLectureSlideStructureNormalized;
	$: currentLectureSlideNotesNormalized = JSON.stringify(
		(data.lectureSlideConfig?.pages || []).map((page) => ({
			position: page.position,
			user_notes: page.user_notes || ''
		}))
	);
	$: lectureSlideNotesNormalized = JSON.stringify(
		lectureSlidePageDrafts.map((page) => ({
			position: page.position,
			user_notes: page.user_notes || ''
		}))
	);
	$: lectureSlideNotesChanged =
		hasSetLectureSlidePageDrafts &&
		lectureSlideNotesNormalized !== currentLectureSlideNotesNormalized;

	$: currentLectureSlideNarrationNormalized = JSON.stringify(
		(data.lectureSlideConfig?.pages || []).map((page) => ({
			position: page.position,
			narration_text:
				(page.content_kind || 'slide') === 'video' && !page.video_muted
					? ''
					: page.narration_text || ''
		}))
	);

	$: lectureSlideNarrationNormalized = JSON.stringify(
		lectureSlidePageDrafts.map((page) => ({
			position: page.position,
			narration_text:
				page.content_kind === 'video' && !page.video_muted ? '' : page.narration_text || ''
		}))
	);

	$: lectureSlideNarrationChanged =
		hasSetLectureSlidePageDrafts &&
		lectureSlideNarrationNormalized !== currentLectureSlideNarrationNormalized;

	$: lectureSlidePagesChanged =
		hasSetLectureSlidePageDrafts &&
		JSON.stringify(
			lectureSlidePageDrafts.map((page) => ({
				position: page.position,
				content_kind: page.content_kind,
				video_muted: page.video_muted ?? false,
				source_page_number: page.source_page_number ?? null,
				media_stored_object_id: page.media_stored_object_id ?? null,
				user_notes: page.user_notes || '',
				narration_text:
					page.content_kind === 'video' && !page.video_muted ? '' : page.narration_text || ''
			}))
		) !== currentLectureSlidePagesNormalized;
	$: currentLectureSlideQuestionsNormalized = JSON.stringify(
		sortLectureSlideQuestionComparables(
			currentLectureSlideQuestionDraftInputs(data.lectureSlideConfig).map(
				lectureSlideQuestionInputComparable
			)
		)
	);
	$: lectureSlideQuestionsNormalized = JSON.stringify(
		sortLectureSlideQuestionComparables(
			lectureSlideQuestionDrafts.map(lectureSlideQuestionComparable)
		)
	);
	$: lectureSlideQuestionsChanged =
		hasSetLectureSlideQuestionDrafts &&
		lectureSlideQuestionsNormalized !== currentLectureSlideQuestionsNormalized;
	$: lectureSlideQuestionDraftsRequireGeneration =
		lectureSlideQuestionsChanged &&
		lectureSlideQuestionDrafts.some((question) => question.mode !== 'complete');
	$: lectureSlideCompleteQuestionsChanged =
		lectureSlideQuestionsChanged && !lectureSlideQuestionDraftsRequireGeneration;
	$: currentLectureSlideAdditionalContextFileSignature = JSON.stringify(
		(currentLectureSlideDeck?.additional_context_files || []).map(
			lectureSlideContextFileMetadataSignature
		)
	);
	$: lectureSlideAdditionalContextFileSignature = JSON.stringify(
		lectureSlideAdditionalContextFiles.map(lectureSlideContextFileMetadataSignature)
	);
	$: lectureSlideAdditionalContextFilesChanged =
		hasSetLectureSlideAdditionalContextFiles &&
		lectureSlideAdditionalContextFileSignature !==
			currentLectureSlideAdditionalContextFileSignature;
	$: lectureSlideContextInstructionsFile =
		lectureSlideAdditionalContextFiles.find(
			(file) => file.id === lectureSlideContextInstructionsFileId
		) || null;
	$: lectureSlideAdditionalContextTotalSize =
		(selectedLectureSlideDeck?.size || 0) +
		lectureSlideAdditionalContextFiles.reduce((total, file) => total + file.size, 0);
	$: lectureSlideDeckIdChanged =
		(selectedLectureSlideDeck?.id ?? null) !== (currentLectureSlideDeck?.id ?? null);
	$: originalSlideGenerationPrompt =
		data.lectureSlideConfig?.generation_prompt || lectureSlideDefaultGenerationPrompt;
	$: originalSlideNarrationPrompt =
		data.lectureSlideConfig?.narration_prompt || lectureSlideDefaultNarrationPrompt;
	$: slideGenerationPromptChanged =
		hasSetSlideGenerationPrompt && slideGenerationPrompt !== originalSlideGenerationPrompt;
	$: slideNarrationPromptChanged =
		hasSetSlideNarrationPrompt && slideNarrationPrompt !== originalSlideNarrationPrompt;
	$: slideGenerationPromptEditedFromDefault =
		slideGenerationPrompt !== lectureSlideDefaultGenerationPrompt;
	$: slideNarrationPromptEditedFromDefault =
		slideNarrationPrompt !== lectureSlideDefaultNarrationPrompt;
	$: lectureSlideVoiceChanged = voiceId.trim() !== currentVoiceId.trim();
	$: lectureSlideSourceUrl =
		selectedLectureSlideDeck && data.class?.id
			? api.lectureSlideSourceUrl(
					data.class.id,
					selectedLectureSlideDeck.id,
					data.isCreating || selectedLectureSlideDeck.id !== currentLectureSlideDeck?.id
						? null
						: data.assistantId
				)
			: '';
	$: selectedLectureSlideIndex = lectureSlidePages.findIndex(
		(page) => page.position === selectedLectureSlidePosition
	);
	$: selectedLectureSlideLabel =
		selectedLectureSlideIndex >= 0
			? selectedLectureSlidePage?.content_kind === 'slide'
				? `Slide ${(selectedLectureSlidePage.source_page_number ?? selectedLectureSlideIndex) + 1} · item ${selectedLectureSlideIndex + 1} of ${lectureSlidePages.length}`
				: `${selectedLectureSlidePage?.content_kind === 'gif' ? 'GIF' : selectedLectureSlidePage?.content_kind === 'video' ? 'Video' : 'Image'} · item ${selectedLectureSlideIndex + 1} of ${lectureSlidePages.length}`
			: 'No slide selected';
	$: selectedLectureSlideHasNarration =
		!!selectedLectureSlidePage &&
		((data.lectureSlideConfig?.pages || []).some(
			(page) =>
				page.position === selectedLectureSlidePage?.position &&
				(page.narration_text || '').trim().length > 0
		) ||
			(selectedLectureSlidePage.narration_text || '').trim().length > 0);
	$: selectedLectureSlideQuestions = selectedLectureSlidePage
		? orderedLectureSlideQuestions.filter(
				(question) => question.slide_position === selectedLectureSlidePage?.position
			)
		: [];
	$: selectedLectureSlideQuestion =
		lectureSlideQuestionDrafts.find(
			(question) => question.client_id === selectedLectureSlideQuestionClientId
		) || null;
	$: orderedLectureSlideQuestions = [...lectureSlideQuestionDrafts].sort((left, right) =>
		left.slide_position === right.slide_position
			? lectureSlideQuestionDraftSequence(left.client_id) -
				lectureSlideQuestionDraftSequence(right.client_id)
			: left.slide_position - right.slide_position
	);
	const lectureSlideQuestionNumber = (questionClientId: string | null | undefined) =>
		orderedLectureSlideQuestions.findIndex((question) => question.client_id === questionClientId) +
		1;
	$: selectedLectureSlideQuestionNumber = lectureSlideQuestionNumber(
		selectedLectureSlideQuestion?.client_id
	);
	$: selectedLectureSlideQuestionModeDetails = selectedLectureSlideQuestion
		? lectureSlideQuestionModeDetails[selectedLectureSlideQuestion.mode]
		: null;
	const selectLectureSlide = (position: number) => {
		selectedLectureSlidePosition = position;
		selectedLectureSlideQuestionClientId = null;
	};
	const selectLectureSlideQuestion = (question: LectureSlideQuestionDraft) => {
		selectedLectureSlidePosition = question.slide_position;
		selectedLectureSlideQuestionClientId = question.client_id;
	};
	const goToAdjacentLectureSlide = (delta: number) => {
		if (selectedLectureSlideIndex < 0) {
			return;
		}
		const next = lectureSlidePages[selectedLectureSlideIndex + delta];
		if (next) {
			selectLectureSlide(next.position);
		}
	};

	const addLectureSlideQuestion = (
		slidePosition = selectedLectureSlidePosition,
		mode: api.LectureSlideQuestionDraftMode = 'complete'
	) => {
		const question: LectureSlideQuestionDraft = {
			id: null,
			client_id: nextLectureSlideQuestionDraftId(),
			mode,
			slide_position: slidePosition,
			question_text: '',
			intro_text: '',
			options:
				mode === 'complete'
					? [
							{
								id: null,
								client_id: nextLectureSlideQuestionDraftId(),
								option_text: '',
								post_answer_text: '',
								correct: true
							},
							{
								id: null,
								client_id: nextLectureSlideQuestionDraftId(),
								option_text: '',
								post_answer_text: '',
								correct: false
							}
						]
					: []
		};
		lectureSlideQuestionDrafts = [...lectureSlideQuestionDrafts, question].sort((left, right) =>
			left.slide_position === right.slide_position
				? lectureSlideQuestionDraftSequence(left.client_id) -
					lectureSlideQuestionDraftSequence(right.client_id)
				: left.slide_position - right.slide_position
		);
		selectLectureSlideQuestion(question);
	};

	const setLectureSlideQuestionMode = (
		questionClientId: string,
		mode: api.LectureSlideQuestionDraftMode
	) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) => {
			if (question.client_id !== questionClientId) {
				return question;
			}
			if (mode === 'complete') {
				const hasValidCorrectOptions =
					question.options.filter((option) => option.correct).length <= 1;
				const existingOptions = question.options.map((option, index) => ({
					...option,
					correct:
						question.options.length > 1 && (hasValidCorrectOptions ? option.correct : index === 0)
				}));
				return {
					...question,
					mode,
					options: [
						...existingOptions,
						...Array.from({ length: Math.max(0, 1 - existingOptions.length) }, () => ({
							id: null,
							client_id: nextLectureSlideQuestionDraftId(),
							option_text: '',
							post_answer_text: '',
							correct: false
						}))
					]
				};
			}
			return { ...question, mode, type: 'single_select' as api.LectureSlideQuestionType };
		});
	};

	const updateLectureSlideQuestionDraft = (
		questionClientId: string,
		field: 'question_text' | 'intro_text' | 'passing_criteria',
		value: string
	) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) =>
			question.client_id === questionClientId ? { ...question, [field]: value } : question
		);
	};

	const updateLectureSlideQuestionOptionDraft = (
		questionClientId: string,
		optionClientId: string,
		field: 'option_text' | 'post_answer_text',
		value: string
	) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) =>
			question.client_id === questionClientId
				? {
						...question,
						options: question.options.map((option) =>
							option.client_id === optionClientId ? { ...option, [field]: value } : option
						)
					}
				: question
		);
	};

	const setLectureSlideQuestionCorrectOption = (
		questionClientId: string,
		optionClientId: string | null
	) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) =>
			question.client_id === questionClientId
				? {
						...question,
						options: question.options.map((option) => ({
							...option,
							correct:
								(question.mode === 'partial' || question.options.length > 1) &&
								option.client_id === optionClientId
						}))
					}
				: question
		);
	};

	const addLectureSlideQuestionOption = (questionClientId: string) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) =>
			question.client_id === questionClientId
				? {
						...question,
						options: [
							...question.options,
							{
								id: null,
								client_id: nextLectureSlideQuestionDraftId(),
								option_text: '',
								post_answer_text: '',
								correct: false
							}
						]
					}
				: question
		);
	};

	const removeLectureSlideQuestionOption = (questionClientId: string, optionClientId: string) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) => {
			if (question.client_id !== questionClientId || question.options.length <= 1) {
				return question;
			}
			const removedOption = question.options.find((option) => option.client_id === optionClientId);
			const nextOptions = question.options.filter((option) => option.client_id !== optionClientId);
			if (question.mode === 'complete' && nextOptions.length === 1) {
				nextOptions[0] = { ...nextOptions[0], correct: false };
			} else if (removedOption?.correct && nextOptions.length > 0) {
				nextOptions[0] = { ...nextOptions[0], correct: true };
			}
			return { ...question, options: nextOptions };
		});
	};

	const removeLectureSlideQuestion = (questionClientId: string) => {
		const removedQuestion = lectureSlideQuestionDrafts.find(
			(question) => question.client_id === questionClientId
		);
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.filter(
			(question) => question.client_id !== questionClientId
		);
		if (selectedLectureSlideQuestionClientId === questionClientId) {
			selectedLectureSlideQuestionClientId = null;
			if (removedQuestion) {
				selectedLectureSlidePosition = removedQuestion.slide_position;
			}
		}
	};
	let hidePrompt = data.isCreating;
	let hasSetHidePrompt = false;
	$: if (
		assistant?.hide_prompt !== undefined &&
		assistant?.hide_prompt !== null &&
		!hasSetHidePrompt
	) {
		hidePrompt = assistant?.hide_prompt;
		hasSetHidePrompt = true;
	}
	let useLatex = data.isCreating;
	let hasSetUseLatex = false;
	$: if (assistant?.use_latex !== undefined && assistant?.use_latex !== null && !hasSetUseLatex) {
		useLatex = assistant?.use_latex;
		hasSetUseLatex = true;
	}
	let useMermaid = data.isCreating;
	let hasSetUseMermaid = false;
	$: if (
		assistant?.use_mermaid !== undefined &&
		assistant?.use_mermaid !== null &&
		!hasSetUseMermaid
	) {
		useMermaid = assistant.use_mermaid;
		hasSetUseMermaid = true;
	}
	let useSvg = data.isCreating;
	let hasSetUseSvg = false;
	$: if (assistant?.use_svg !== undefined && assistant?.use_svg !== null && !hasSetUseSvg) {
		useSvg = assistant.use_svg;
		hasSetUseSvg = true;
	}
	$: if (isLectureMode && (!useLatex || !useMermaid || !useSvg)) {
		useLatex = true;
		useMermaid = true;
		useSvg = true;
	}
	let mcpServersLocal: MCPServerToolInput[] = [];
	$: mcpServersFromRequest = data.mcpServers.slice();
	let hasSetMCPServers = false;
	$: if (data.mcpServers !== undefined && data.mcpServers !== null && !hasSetMCPServers) {
		mcpServersLocal = data.mcpServers.slice();
		hasSetMCPServers = true;
	}
	let showMCPServerModal = false;
	let mcpServerEditIndex: number | null = null;

	$: mcpServerEditFromServer =
		mcpServerEditIndex !== null ? mcpServersFromRequest[mcpServerEditIndex] : null;
	$: mcpServerEdit = mcpServerEditIndex !== null ? mcpServersLocal[mcpServerEditIndex] : null;

	const saveMCPServerAndCloseModal = (server: MCPServerToolInput, index: number | null) => {
		if (!server) {
			sadToast('Error: MCP Server data is missing.');
			return;
		}
		if (index !== null) {
			mcpServersLocal[index] = server;
		} else {
			mcpServersLocal = [...mcpServersLocal, server];
		}
		mcpServerEditIndex = null;
		showMCPServerModal = false;
	};

	const resetDraftMCPServerAndCloseModal = () => {
		mcpServerEditIndex = null;
		showMCPServerModal = false;
	};

	const removeServer = (index: number) => {
		mcpServersLocal = mcpServersLocal.filter((_, i) => i !== index);
	};

	let selectedFileSearchFiles = writable(
		data.selectedFileSearchFiles.slice().map((f) => f.file_id)
	);
	let selectedCodeInterpreterFiles = writable(
		data.selectedCodeInterpreterFiles.slice().map((f) => f.file_id)
	);

	// The list of adhoc files being uploaded.
	let privateUploadFSFileInfo = writable<FileUploadInfo[]>([]);
	let privateUploadCIFileInfo = writable<FileUploadInfo[]>([]);
	const trashPrivateFileIds = writable<number[]>([]);
	$: uploadingFSPrivate = $privateUploadFSFileInfo.some((f) => f.state === 'pending');
	$: uploadingCIPrivate = $privateUploadCIFileInfo.some((f) => f.state === 'pending');
	$: privateFSSessionFiles = $privateUploadFSFileInfo
		.filter((f) => f.state === 'success')
		.map((f) => f.response as ServerFile);
	$: privateCISessionFiles = $privateUploadCIFileInfo
		.filter((f) => f.state === 'success')
		.map((f) => f.response as ServerFile);
	$: allFSPrivateFiles = [
		...data.selectedFileSearchFiles.slice().filter((f) => f.private),
		...privateFSSessionFiles
	];
	$: allCIPrivateFiles = [
		...data.selectedCodeInterpreterFiles.slice().filter((f) => f.private),
		...privateCISessionFiles
	];

	const fileSearchMetadata = {
		value: 'file_search',
		name: 'File Search',
		description:
			'File Search augments the Assistant with knowledge from outside its model using documents you provide.',
		max_count: 1000
	};
	const codeInterpreterMetadata = {
		value: 'code_interpreter',
		name: 'Code Interpreter',
		description:
			'Code Interpreter can process files with diverse data and formatting, and generate files with data and images of graphs. Code Interpreter allows your Assistant to run code iteratively to solve challenging code and math problems.',
		max_count: 20
	};
	const webSearchMetadata = {
		value: 'web_search',
		name: 'Web Search',
		description:
			'Web search allows models to access up-to-date information from the internet and provide answers with sourced citations.'
	};
	const mcpServerMetadata = {
		value: 'mcp_server',
		name: 'MCP Servers',
		description:
			'Use remote MCP servers to give models new capabilities. MCP Server support is currently in preview and may be unstable. Do not use for important tasks. Make sure you trust the MCP server you are connecting to.'
	};
	const defaultTools = [{ type: 'file_search' }];
	const mcpAuthTypeLabels: Record<MCPAuthType, string> = {
		token: 'Access token/API key',
		header: 'Custom headers',
		none: 'None'
	};

	const normalizeMcpServersForCompare = (servers: MCPServerToolInput[]) =>
		servers
			.map((server) => ({
				server_label: server.server_label ?? '',
				server_url: server.server_url ?? '',
				display_name: server.display_name ?? '',
				auth_type: server.auth_type ?? 'none',
				authorization_token: server.authorization_token ?? '',
				description: server.description ?? '',
				enabled: server.enabled ?? true,
				headers: server.headers
					? Object.entries(server.headers)
							.map(([key, value]) => [key, value])
							.sort(([a], [b]) => a.localeCompare(b))
					: []
			}))
			.sort((a, b) => {
				const labelCompare = a.server_label.localeCompare(b.server_label);
				if (labelCompare !== 0) {
					return labelCompare;
				}
				return a.server_url.localeCompare(b.server_url);
			});

	const areMcpServersEqual = (left: MCPServerToolInput[], right: MCPServerToolInput[]) =>
		JSON.stringify(normalizeMcpServersForCompare(left)) ===
		JSON.stringify(normalizeMcpServersForCompare(right));

	const cleanMcpServerForRequest = (server: MCPServerToolInput): MCPServerToolInput => {
		const cleaned: MCPServerToolInput = {
			server_label: server.server_label?.trim() || undefined,
			display_name: server.display_name.trim(),
			server_url: server.server_url.trim(),
			auth_type: server.auth_type,
			description: server.description?.trim() || undefined,
			enabled: server.enabled ?? true
		};

		if (server.auth_type === 'token' && server.authorization_token) {
			cleaned.authorization_token = server.authorization_token;
		}
		if (server.auth_type === 'header' && server.headers && Object.keys(server.headers).length) {
			cleaned.headers = server.headers;
		}

		return cleaned;
	};

	let enforceClassicAssistantsForVoice = false;
	let createClassicAssistantByProviderOrUser = false;
	let hasSetCreateClassicAssistant = false;
	$: if (
		data?.enforceClassicAssistants !== undefined &&
		data?.enforceClassicAssistants !== null &&
		!hasSetCreateClassicAssistant
	) {
		createClassicAssistantByProviderOrUser = data?.enforceClassicAssistants;
		hasSetCreateClassicAssistant = true;
	}
	$: createClassicAssistant = isLectureMode
		? false
		: createClassicAssistantByProviderOrUser ||
			(interactionMode === 'voice' && enforceClassicAssistantsForVoice);

	$: isClassicRequired = isLectureMode
		? false
		: data?.enforceClassicAssistants ||
			(interactionMode === 'voice' && enforceClassicAssistantsForVoice);

	$: modelModes = getAssistantModelModes(
		data.models,
		data.isCreating ? undefined : assistant?.interaction_mode
	);
	$: initialTools = (assistant?.tools ? (JSON.parse(assistant.tools) as Tool[]) : defaultTools).map(
		(t) => t.type
	);

	const fixedVersionModelLabel = 'Fixed version';
	$: modelNameDict = data.models.reduce<{ [key: string]: string }>((acc, model) => {
		acc[model.id] = model.name + (model.is_latest ? '' : ` (${fixedVersionModelLabel})`);
		return acc;
	}, {});
	let forcedAssistantVersion: number | null = null;
	$: assistantVersion = forcedAssistantVersion || assistant?.version || null;
	$: isUsingClassicAssistantVersion =
		(data.isCreating && createClassicAssistant) || (!data.isCreating && assistantVersion !== 3);

	const buildModelOption = (model: api.AssistantModel): api.AssistantModelOptions => ({
		value: model.id,
		name: model.name,
		description: model.description,
		supports_vision:
			model.supports_vision &&
			(!isUsingClassicAssistantVersion ||
				model.vision_support_override === undefined ||
				model.vision_support_override),
		supports_reasoning: model.supports_reasoning,
		is_new: model.is_new,
		highlight: model.highlight
	});
	const getModelReleaseFamily = (modelId: string) =>
		modelId.match(/^(gpt-[56](?:\.\d+)?)(?:-(?:astra|sol|terra|luna|mini|nano))?$/)?.[1] ??
		modelId.match(/^(gpt-realtime-\d+(?:\.\d+)?)(?:-mini)?$/)?.[1] ??
		modelId;
	const getModelVariant = (modelId: string) =>
		modelId.match(/^gpt-\d+(?:\.\d+)?-(astra|sol|terra|luna|mini|nano)(?:-|$)/)?.[1] ?? 'standard';
	let allowSwitchingAssistantVersion = false;
	let convertToNextGen: boolean | null = null;
	$: canSwitchAssistantVersion =
		!data.isCreating &&
		interactionMode === 'voice' &&
		!data?.enforceClassicAssistants &&
		!isLectureMode &&
		allowSwitchingAssistantVersion;
	$: if (convertToNextGen !== null && !canSwitchAssistantVersion) {
		convertToNextGen = null;
		forcedAssistantVersion = null;
	}
	$: if (data.isCreating && isLectureMode) {
		forcedAssistantVersion = 3;
		convertToNextGen = null;
	}
	$: statusComponents = (data.statusComponents || {}) as Partial<
		Record<string, api.StatusComponentUpdate[]>
	>;
	let latestIncidentUpdateTimestamps: Record<string, number> = {};
	$: latestIncidentUpdateTimestamps = computeLatestIncidentTimestamps(statusComponents);
	$: statusComponentId = data.isCreating
		? createClassicAssistant
			? api.STATUS_COMPONENT_IDS.classic
			: api.STATUS_COMPONENT_IDS.nextGen
		: assistantVersion === 3
			? api.STATUS_COMPONENT_IDS.nextGen
			: api.STATUS_COMPONENT_IDS.classic;
	$: assistantStatusUpdates = filterLatestIncidentUpdates(
		statusComponents[statusComponentId],
		latestIncidentUpdateTimestamps
	);
	let selectableModels: api.AssistantModel[] = [];
	$: {
		const selectedAssistantModel = assistant?.model;

		selectableModels =
			data.models.filter(
				(model) =>
					model.type === modelInteractionMode &&
					(isUsingClassicAssistantVersion
						? model.supports_classic_assistants
						: model.supports_next_gen_assistants) &&
					(!(model.hide_in_model_selector ?? false) ||
						(!data.isCreating && model.id === selectedAssistantModel))
			) || [];
	}
	$: latestModelOptions = (selectableModels.filter((model) => model.is_latest) || []).map(
		buildModelOption
	);
	$: hiddenModelNames = (
		data.models.filter(
			(model) => (model.hide_in_model_selector ?? false) && model.type === modelInteractionMode
		) || []
	).map((model) => model.id);
	let selectedModel = '';

	$: if (
		((latestModelOptions.length > 0 || versionedModelOptions.length > 0) && !selectedModel) ||
		(!latestModelOptions.map((m) => m.value).includes(selectedModel) &&
			!versionedModelOptions.map((m) => m.value).includes(selectedModel))
	) {
		if (
			!data.isCreating &&
			assistant?.model &&
			!data.models.some((model) => model.id === assistant.model) &&
			modelInteractionMode === (assistant.interaction_mode === 'voice' ? 'voice' : 'chat')
		) {
			selectedModel = assistant.model;
		} else if (
			latestModelOptions.map((m) => m.value).includes(assistant?.model || '') ||
			hiddenModelNames.includes(assistant?.model || '')
		) {
			selectedModel = assistant?.model || latestModelOptions[0].value;
		} else if (
			versionedModelOptions.map((m) => m.value).includes(assistant?.model || '') ||
			hiddenModelNames.includes(assistant?.model || '')
		) {
			selectedModel = assistant?.model || versionedModelOptions[0].value;
		} else if (latestModelOptions.length > 0) {
			const highlighted = latestModelOptions.find((m) => m.highlight);
			selectedModel = highlighted ? highlighted.value : latestModelOptions[0].value;
		} else if (versionedModelOptions.length > 0) {
			const highlighted = versionedModelOptions.find((m) => m.highlight);
			selectedModel = highlighted ? highlighted.value : versionedModelOptions[0].value;
		} else {
			selectedModel = '';
		}
	}
	const defaultCheckInstructions = data.lectureLessonEditorConfig?.lecture_check_instructions ?? '';
	let lectureCheckInstructions =
		data.assistant?.lecture_check_instructions ?? defaultCheckInstructions;
	let lectureGenerationModel = data.assistant?.lecture_generation_model ?? '';
	let lectureGeminiModel =
		data.assistant?.lecture_gemini_model ?? data.geminiModels?.default_model.id ?? '';
	$: generationModels = data.models.filter(
		(model) =>
			model.type === 'chat' &&
			model.supports_next_gen_assistants &&
			model.is_available !== false &&
			!model.hide_in_model_selector
	);
	$: selectedModelName = modelNameDict[selectedModel] || selectedModel;
	let selectedModelRecord: api.AssistantModel | undefined;
	$: selectedModelRecord = data.models.find((model) => model.id === selectedModel);
	$: selectedModelUnavailable = !selectedModelRecord || selectedModelRecord.is_available === false;
	$: versionedModelOptions = (selectableModels.filter((model) => !model.is_latest) || []).map(
		buildModelOption
	);
	let availableModelIds: string[] = [];
	let selectedModelDeprecated = false;
	let showNewerModelsAvailableBadge = false;
	let selectedModelGroupModels: api.AssistantModel[] = [];
	$: availableModelIds = [...latestModelOptions, ...versionedModelOptions].map(
		(model) => model.value
	);
	$: selectedModelDeprecated =
		!!selectedModel &&
		((selectedModelRecord?.hide_in_model_selector ?? false) ||
			!availableModelIds.includes(selectedModel));
	$: selectedModelGroupModels = selectedModelRecord
		? selectableModels.filter((model) => model.is_latest === selectedModelRecord.is_latest)
		: [];
	$: showNewerModelsAvailableBadge =
		!!selectedModelRecord &&
		selectedModelGroupModels.some(
			(model) =>
				getModelVariant(model.id) === getModelVariant(selectedModelRecord.id) &&
				getModelReleaseFamily(model.id) !== getModelReleaseFamily(selectedModelRecord.id) &&
				model.sort_order < selectedModelRecord.sort_order
		);
	$: supportVisionModels = (data.models.filter((model) => model.supports_vision) || []).map(
		(model) => model.id
	);
	$: supportFileSearchModels = (
		data.models.filter((model) => model.supports_file_search) || []
	).map((model) => model.id);
	$: supportsFileSearch = supportFileSearchModels.includes(selectedModel);
	$: supportCodeInterpreterModels = (
		data.models.filter((model) => model.supports_code_interpreter) || []
	).map((model) => model.id);
	$: supportsCodeInterpreter = supportCodeInterpreterModels.includes(selectedModel);
	$: supportsTemperature = !!selectedModelRecord?.supports_temperature;
	$: supportsTemperatureWithReasoningNone =
		!!selectedModelRecord?.supports_temperature_with_reasoning_none;
	$: supportReasoningModels = (data.models.filter((model) => model.supports_reasoning) || []).map(
		(model) => model.id
	);
	$: supportMinimalReasoningEffortModels = (
		data.models.filter((model) => model.supports_minimal_reasoning_effort) || []
	).map((model) => model.id);
	$: supportNoneReasoningEffortModels = (
		data.models.filter((model) => model.supports_none_reasoning_effort) || []
	).map((model) => model.id);
	$: supportsReasoning = supportReasoningModels.includes(selectedModel);
	$: supportsMinimalReasoningEffort = supportMinimalReasoningEffortModels.includes(selectedModel);
	$: supportsNoneReasoningEffort = supportNoneReasoningEffortModels.includes(selectedModel);
	$: supportsToolsWithNoneReasoningEffort =
		!!selectedModelRecord?.supports_tools_with_none_reasoning_effort;
	$: supportsTemperatureForCurrentReasoning =
		supportsTemperature || (supportsTemperatureWithReasoningNone && reasoningEffortValue === -1);
	$: lowestReasoningDisablesTools =
		supportsReasoning &&
		reasoningEffortValue === -1 &&
		(!supportsNoneReasoningEffort || !supportsToolsWithNoneReasoningEffort);
	$: lowestReasoningToolsWarning =
		supportsReasoning &&
		reasoningEffortValue === -1 &&
		supportsNoneReasoningEffort &&
		supportsToolsWithNoneReasoningEffort;
	$: lowestReasoningEffortLabel = supportsNoneReasoningEffort ? 'None' : 'Minimal';
	$: supportsVerbosityModels = (data.models.filter((model) => model.supports_verbosity) || []).map(
		(model) => model.id
	);
	$: supportsVerbosity = supportsVerbosityModels.includes(selectedModel);
	$: supportsWebSearchModels = (data.models.filter((model) => model.supports_web_search) || []).map(
		(model) => model.id
	);
	$: supportsWebSearch = supportsWebSearchModels.includes(selectedModel);
	$: supportsMCPServerModels = (data.models.filter((model) => model.supports_mcp_server) || []).map(
		(model) => model.id
	);
	$: supportsMCPServer = supportsMCPServerModels.includes(selectedModel);
	$: supportsVision = supportVisionModels.includes(selectedModel);
	$: visionSupportOverride = data.models.find(
		(model) => model.id === selectedModel
	)?.vision_support_override;
	$: effectiveVisionSupportOverride = isUsingClassicAssistantVersion
		? visionSupportOverride
		: undefined;
	$: finalVisionSupport = effectiveVisionSupportOverride ?? supportsVision;
	let allowVisionUpload = true;
	$: asstFSFiles = [...data.files, ...allFSPrivateFiles];
	$: asstCIFiles = [...data.files, ...allCIPrivateFiles];

	let fileSearchOptions: SelectOptionType<string>[] = [];
	let codeInterpreterOptions: SelectOptionType<string>[] = [];
	const fileSearchFilter = data.uploadInfo.getFileSupportFilter({
		code_interpreter: false,
		file_search: true,
		vision: false
	});
	const codeInterpreterFilter = data.uploadInfo.getFileSupportFilter({
		code_interpreter: true,
		file_search: false,
		vision: false
	});

	$: fileSearchOptions = (asstFSFiles || [])
		.filter(fileSearchFilter)
		.map((file) => ({ value: file.file_id, name: file.name }));
	$: codeInterpreterOptions = (asstCIFiles || [])
		.filter(codeInterpreterFilter)
		.map((file) => ({ value: file.file_id, name: file.name }));

	let fileSearchToolSelect = false;
	let hasSetFileSearchToolSelect = false;
	$: if (initialTools !== undefined && initialTools !== null && !hasSetFileSearchToolSelect) {
		fileSearchToolSelect = initialTools.includes('file_search');
		hasSetFileSearchToolSelect = true;
	}
	let codeInterpreterToolSelect = false;
	let hasSetCodeInterpreterToolSelect = false;
	$: if (initialTools !== undefined && initialTools !== null && !hasSetCodeInterpreterToolSelect) {
		codeInterpreterToolSelect = initialTools.includes('code_interpreter');
		hasSetCodeInterpreterToolSelect = true;
	}
	let webSearchToolSelect = false;
	let hasSetWebSearchToolSelect = false;
	$: if (initialTools !== undefined && initialTools !== null && !hasSetWebSearchToolSelect) {
		webSearchToolSelect = initialTools.includes('web_search');
		hasSetWebSearchToolSelect = true;
	}
	let hasDefaultedLectureWebSearch = false;
	$: if (data.isCreating && isLectureMode && !hasDefaultedLectureWebSearch) {
		webSearchToolSelect = true;
		hasDefaultedLectureWebSearch = true;
	}
	let mcpServerToolSelect = false;
	let hasSetMCPServerToolSelect = false;
	$: if (initialTools !== undefined && initialTools !== null && !hasSetMCPServerToolSelect) {
		mcpServerToolSelect = initialTools.includes('mcp_server');
		hasSetMCPServerToolSelect = true;
	}
	let isPublished = false;
	let hasSetIsPublished = false;
	$: if (
		assistant?.published !== undefined &&
		assistant?.published !== null &&
		!hasSetIsPublished
	) {
		isPublished = !!assistant?.published;
		hasSetIsPublished = true;
	}
	let useImageDescriptions = false;
	let hasSetImageDescriptions = false;
	$: if (
		assistant?.use_image_descriptions !== undefined &&
		assistant?.use_image_descriptions !== null &&
		!hasSetImageDescriptions
	) {
		useImageDescriptions = assistant?.use_image_descriptions;
		hasSetImageDescriptions = true;
	}
	let assistantShouldMessageFirst = false;
	let hasSetAssistantShouldMessageFirst = false;
	$: if (
		assistant?.assistant_should_message_first !== undefined &&
		assistant?.assistant_should_message_first !== null &&
		!hasSetAssistantShouldMessageFirst
	) {
		assistantShouldMessageFirst = assistant?.assistant_should_message_first;
		hasSetAssistantShouldMessageFirst = true;
	}
	let allowLessonTimelineBypass = false;
	let hasSetAllowLessonTimelineBypass = false;
	$: if (
		assistant?.allow_lesson_timeline_bypass !== undefined &&
		assistant?.allow_lesson_timeline_bypass !== null &&
		!hasSetAllowLessonTimelineBypass
	) {
		allowLessonTimelineBypass = assistant.allow_lesson_timeline_bypass;
		hasSetAllowLessonTimelineBypass = true;
	}
	const realtimeEagernessOptions: { value: api.RealtimeEagerness; label: string }[] = [
		{ value: 'auto', label: 'Auto' },
		{ value: 'low', label: 'Low' },
		{ value: 'medium', label: 'Medium' },
		{ value: 'high', label: 'High' }
	];
	const realtimeVadModeOptions: { value: api.RealtimeVadMode; label: string }[] = [
		{ value: 'server_vad', label: 'Normal' },
		{ value: 'semantic_vad', label: 'Semantic' }
	];
	const realtimeNoiseReductionOptions: { value: api.RealtimeNoiseReduction; label: string }[] = [
		{ value: 'none', label: 'Off' },
		{ value: 'near_field', label: 'Near field' },
		{ value: 'far_field', label: 'Far field' }
	];
	const realtimeVoiceOptions: { value: api.RealtimeVoice; label: string }[] = [
		{ value: 'alloy', label: 'Alloy' },
		{ value: 'ash', label: 'Ash' },
		{ value: 'ballad', label: 'Ballad' },
		{ value: 'cedar', label: 'Cedar (recommended)' },
		{ value: 'coral', label: 'Coral' },
		{ value: 'echo', label: 'Echo' },
		{ value: 'marin', label: 'Marin (recommended)' },
		{ value: 'sage', label: 'Sage' },
		{ value: 'shimmer', label: 'Shimmer' },
		{ value: 'verse', label: 'Verse' }
	];
	const realtimeVoicePreviewUrl = (voice: api.RealtimeVoice) =>
		`https://cdn.openai.com/API/voice-previews/${voice}.flac`;
	const realtimeTranscriptionModelOptions: {
		value: api.RealtimeTranscriptionModel;
		label: string;
	}[] = [
		{ value: 'whisper-1', label: 'Whisper 1' },
		{ value: 'gpt-realtime-whisper', label: 'GPT Realtime Whisper' }
	];
	let realtimeVadModeValue: api.RealtimeVadMode = 'semantic_vad';
	let realtimeEagernessValue: api.RealtimeEagerness = 'auto';
	let realtimeVadThresholdValue = 0.5;
	let realtimeVadPrefixPaddingSecondsValue = 0.3;
	let realtimeVadSilenceDurationSecondsValue = 0.5;
	let realtimeVadIdleTimeoutSecondsValue: number | null = null;
	let realtimeVoiceValue: api.RealtimeVoice = 'marin';
	let realtimeSpeedValue = 1.0;
	let realtimeNoiseReductionValue: api.RealtimeNoiseReduction = 'far_field';
	let realtimeTranscriptionModelValue: api.RealtimeTranscriptionModel = 'whisper-1';
	let elevenlabsStabilityValue = DEFAULT_ELEVENLABS_STABILITY;
	let elevenlabsSimilarityBoostValue = DEFAULT_ELEVENLABS_SIMILARITY_BOOST;
	let elevenlabsUseSpeakerBoostValue = DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST;
	let elevenlabsStyleValue = DEFAULT_ELEVENLABS_STYLE;
	let elevenlabsSpeedValue = DEFAULT_ELEVENLABS_SPEED;
	const normalizeRealtimeVadIdleTimeoutSeconds = (value: string) => {
		if (value === '') {
			return null;
		}
		const seconds = Number(value);
		if (!Number.isFinite(seconds)) {
			return null;
		}
		return Math.min(30, Math.max(5, seconds));
	};
	let hasSetRealtimeEagerness = false;
	$: if (
		assistant?.realtime_eagerness !== undefined &&
		assistant?.realtime_eagerness !== null &&
		!hasSetRealtimeEagerness
	) {
		realtimeEagernessValue = assistant.realtime_eagerness;
		hasSetRealtimeEagerness = true;
	}
	let hasSetRealtimeSettings = false;
	$: if (assistant !== undefined && assistant !== null && !hasSetRealtimeSettings) {
		realtimeVadModeValue = assistant.realtime_vad_mode ?? 'semantic_vad';
		realtimeVadThresholdValue = assistant.realtime_vad_threshold ?? 0.5;
		realtimeVadPrefixPaddingSecondsValue = (assistant.realtime_vad_prefix_padding_ms ?? 300) / 1000;
		realtimeVadSilenceDurationSecondsValue =
			(assistant.realtime_vad_silence_duration_ms ?? 500) / 1000;
		realtimeVadIdleTimeoutSecondsValue =
			assistant.realtime_vad_idle_timeout_ms === null ||
			assistant.realtime_vad_idle_timeout_ms === undefined
				? null
				: assistant.realtime_vad_idle_timeout_ms / 1000;
		realtimeVoiceValue = assistant.realtime_voice ?? 'marin';
		realtimeSpeedValue = assistant.realtime_speed ?? 1.0;
		realtimeNoiseReductionValue = assistant.realtime_noise_reduction ?? 'far_field';
		realtimeTranscriptionModelValue = assistant.realtime_transcription_model ?? 'whisper-1';
		elevenlabsStabilityValue = assistant.elevenlabs_stability ?? DEFAULT_ELEVENLABS_STABILITY;
		elevenlabsSimilarityBoostValue =
			assistant.elevenlabs_similarity_boost ?? DEFAULT_ELEVENLABS_SIMILARITY_BOOST;
		elevenlabsUseSpeakerBoostValue =
			assistant.elevenlabs_use_speaker_boost ?? DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST;
		elevenlabsStyleValue = assistant.elevenlabs_style ?? DEFAULT_ELEVENLABS_STYLE;
		elevenlabsSpeedValue = assistant.elevenlabs_speed ?? DEFAULT_ELEVENLABS_SPEED;
		hasSetRealtimeSettings = true;
	}

	let shouldRecordNameOrVoice = false;
	let hasSetShouldRecordNameOrVoice = false;
	$: if (
		assistant?.should_record_user_information !== undefined &&
		assistant?.should_record_user_information !== null &&
		!hasSetShouldRecordNameOrVoice
	) {
		shouldRecordNameOrVoice = assistant?.should_record_user_information;
		hasSetShouldRecordNameOrVoice = true;
	}

	let preventUserThreadDeletion = false;
	let hasSetPreventUserThreadDeletion = false;
	$: if (
		assistant?.prevent_user_thread_deletion !== undefined &&
		assistant?.prevent_user_thread_deletion !== null &&
		!hasSetPreventUserThreadDeletion
	) {
		preventUserThreadDeletion = assistant.prevent_user_thread_deletion;
		hasSetPreventUserThreadDeletion = true;
	}
	$: if (!shouldRecordNameOrVoice && preventUserThreadDeletion) {
		preventUserThreadDeletion = false;
	}

	let allowUserFileUploads = true;
	let inputMonitoringEnabled = false;
	let hasSetInputMonitoringEnabled = false;
	$: if (assistant && !hasSetInputMonitoringEnabled) {
		inputMonitoringEnabled = assistant.input_moderation_enabled ?? false;
		hasSetInputMonitoringEnabled = true;
	}

	let hasSetAllowUserFileUploads = false;
	$: if (
		assistant?.allow_user_file_uploads !== undefined &&
		assistant?.allow_user_file_uploads !== null &&
		!hasSetAllowUserFileUploads
	) {
		allowUserFileUploads = assistant?.allow_user_file_uploads;
		hasSetAllowUserFileUploads = true;
	}

	let allowUserImageUploads = true;
	let hasSetAllowUserImageUploads = false;
	$: if (
		assistant?.allow_user_image_uploads !== undefined &&
		assistant?.allow_user_image_uploads !== null &&
		!hasSetAllowUserImageUploads
	) {
		allowUserImageUploads = assistant?.allow_user_image_uploads;
		hasSetAllowUserImageUploads = true;
	}

	let disablePromptRandomization = false;
	let hasSetDisablePromptRandomization = false;
	$: if (
		assistant?.disable_prompt_randomization !== undefined &&
		assistant?.disable_prompt_randomization !== null &&
		!hasSetDisablePromptRandomization
	) {
		disablePromptRandomization = assistant?.disable_prompt_randomization;
		hasSetDisablePromptRandomization = true;
	}

	let hideReasoningSummaries = true;
	let hasSetHideReasoningSummaries = false;
	$: if (
		assistant?.hide_reasoning_summaries !== undefined &&
		assistant?.hide_reasoning_summaries !== null &&
		!hasSetHideReasoningSummaries
	) {
		hideReasoningSummaries = assistant?.hide_reasoning_summaries;
		hasSetHideReasoningSummaries = true;
	}

	let hideFileSearchResultQuotes = true;
	let hasSetHideFileSearchResultQuotes = false;
	$: if (
		assistant?.hide_file_search_result_quotes !== undefined &&
		assistant?.hide_file_search_result_quotes !== null &&
		!hasSetHideFileSearchResultQuotes
	) {
		hideFileSearchResultQuotes = assistant?.hide_file_search_result_quotes;
		if (hideFileSearchResultQuotes) {
			hideFileSearchDocumentNames = true;
		}
		hasSetHideFileSearchResultQuotes = true;
	}

	let hideFileSearchDocumentNames = false;
	let hasSetHideFileSearchDocumentNames = false;
	$: if (
		assistant?.hide_file_search_document_names !== undefined &&
		assistant?.hide_file_search_document_names !== null &&
		!hasSetHideFileSearchDocumentNames
	) {
		hideFileSearchDocumentNames = assistant?.hide_file_search_document_names;
		hasSetHideFileSearchDocumentNames = true;
	}

	let hideFileSearchQueries = true;
	let hasSetHideFileSearchQueries = false;
	$: if (
		assistant?.hide_file_search_queries !== undefined &&
		assistant?.hide_file_search_queries !== null &&
		!hasSetHideFileSearchQueries
	) {
		hideFileSearchQueries = assistant?.hide_file_search_queries;
		hasSetHideFileSearchQueries = true;
	}
	$: if (hideFileSearchDocumentNames) {
		hideFileSearchResultQuotes = true;
	}

	let hideCodeInterpreterCode = false;
	let hasSetHideCodeInterpreterCode = false;
	$: if (
		assistant?.hide_code_interpreter_code !== undefined &&
		assistant?.hide_code_interpreter_code !== null &&
		!hasSetHideCodeInterpreterCode
	) {
		hideCodeInterpreterCode = assistant?.hide_code_interpreter_code;
		hasSetHideCodeInterpreterCode = true;
	}

	let hideCodeInterpreterOutput = false;
	let hasSetHideCodeInterpreterOutput = false;
	$: if (
		assistant?.hide_code_interpreter_output !== undefined &&
		assistant?.hide_code_interpreter_output !== null &&
		!hasSetHideCodeInterpreterOutput
	) {
		hideCodeInterpreterOutput = assistant?.hide_code_interpreter_output;
		hasSetHideCodeInterpreterOutput = true;
	}

	let hasSetHideMCPServerCallDetails = false;
	let hideMCPServerCallDetails = true;
	$: if (
		assistant?.hide_mcp_server_call_details !== undefined &&
		assistant?.hide_mcp_server_call_details !== null &&
		!hasSetHideMCPServerCallDetails
	) {
		hideMCPServerCallDetails = assistant?.hide_mcp_server_call_details;
		hasSetHideMCPServerCallDetails = true;
	}

	let hideWebSearchSources = false;
	let hasSetHideWebSearchSources = false;
	$: if (
		assistant?.hide_web_search_sources !== undefined &&
		assistant?.hide_web_search_sources !== null &&
		!hasSetHideWebSearchSources
	) {
		hideWebSearchSources = assistant?.hide_web_search_sources;
		hasSetHideWebSearchSources = true;
	}

	let hideWebSearchActions = false;
	let hasSetHideWebSearchActions = false;
	$: if (
		assistant?.hide_web_search_actions !== undefined &&
		assistant?.hide_web_search_actions !== null &&
		!hasSetHideWebSearchActions
	) {
		hideWebSearchActions = assistant?.hide_web_search_actions;
		if (hideWebSearchActions) {
			hideWebSearchSources = true;
		}
		hasSetHideWebSearchActions = true;
	}

	$: if (hideWebSearchActions) {
		hideWebSearchSources = true;
	}

	// Handle updates from the file upload component.
	const handleFSPrivateFilesChange = (e: CustomEvent<Writable<FileUploadInfo[]>>) => {
		privateUploadFSFileInfo = e.detail;
	};
	const handleCIPrivateFilesChange = (e: CustomEvent<Writable<FileUploadInfo[]>>) => {
		privateUploadCIFileInfo = e.detail;
	};

	// Handle file deletion.
	const removePrivateFiles = async (evt: CustomEvent<Array<number>>) => {
		const files = evt.detail;
		$trashPrivateFileIds = [...$trashPrivateFileIds, ...files];
	};

	let defaultAudioTemperature = 0.8;
	let defaultChatTemperature = 0.2;
	let minChatTemperature = 0.0;
	let maxChatTemperature = 2.0;
	let minAudioTemperature = 0.6;
	let maxAudioTemperature = 1.2;

	const checkForLargeTemperatureChat = (evt: Event) => {
		const target = evt.target as HTMLInputElement;
		const value = target.valueAsNumber;
		if (value > 1.0 && _temperatureValue <= 1.0) {
			if (confirm('Temperatures above 1.0 may lead to nonsensical responses. Are you sure?')) {
				temperatureValue = value;
				_temperatureValue = value;
			} else {
				target.valueAsNumber = _temperatureValue;
				temperatureValue = _temperatureValue;
			}
		} else {
			temperatureValue = value;
			_temperatureValue = value;
		}
	};

	const checkForLargeTemperatureAudio = (evt: Event) => {
		const target = evt.target as HTMLInputElement;
		const value = target.valueAsNumber;
		if (value !== defaultAudioTemperature && _temperatureValue === defaultAudioTemperature) {
			if (
				confirm(
					'For audio models, a temperature of 0.8 is highly recommended for best performance. Are you sure?'
				)
			) {
				temperatureValue = value;
				_temperatureValue = value;
			} else {
				target.valueAsNumber = _temperatureValue;
				temperatureValue = _temperatureValue;
			}
		} else {
			temperatureValue = value;
			_temperatureValue = value;
		}
	};

	let temperatureValue: number;
	let _temperatureValue: number;
	$: if (
		assistant?.temperature !== undefined &&
		assistant?.temperature !== null &&
		temperatureValue === undefined
	) {
		temperatureValue = assistant.temperature;
		_temperatureValue = assistant.temperature;
	}

	const setDefaultModelPrompt = (model: string) => {
		const matchingModels = data.models.filter((m) => m.id === model);
		let found = false;
		matchingModels.forEach((m) => {
			if (m.default_prompt_id) {
				instructions = data.defaultPrompts.find((p) => p.id === m.default_prompt_id)?.prompt || '';
				hasSetInstructions = true;
				found = true;
			}
		});
		if (!found) {
			instructions = '';
			hasSetInstructions = true;
		}
	};

	const changeInteractionMode = async (evt: Event) => {
		const target = evt.target as HTMLInputElement;
		const mode = target.value as api.InteractionMode;
		if (mode === 'voice') {
			forcedAssistantVersion = null;
		} else if (mode === 'lecture_video' || mode === 'lecture_slides') {
			forcedAssistantVersion = 3;
			convertToNextGen = null;
			useLatex = true;
			useMermaid = true;
			useSvg = true;
		} else {
			forcedAssistantVersion = null;
		}
		if (
			assistant?.interaction_mode === mode &&
			assistant?.temperature !== undefined &&
			assistant?.temperature !== null
		) {
			temperatureValue = assistant.temperature;
			_temperatureValue = assistant.temperature;
		} else if (mode === 'voice') {
			temperatureValue = defaultAudioTemperature;
			_temperatureValue = defaultAudioTemperature;
		} else if (mode === 'chat' || mode === 'lecture_video' || mode === 'lecture_slides') {
			temperatureValue = defaultChatTemperature;
			_temperatureValue = defaultChatTemperature;
		}
		if (
			assistant?.interaction_mode === mode &&
			assistant?.instructions !== undefined &&
			assistant?.instructions !== null
		) {
			instructions = assistant.instructions;
			hasSetInstructions = true;
		} else if ((mode === 'lecture_video' || mode === 'lecture_slides') && data.isCreating) {
			instructions = isLectureVideoMode
				? lectureVideoDefaultInstructions
				: lectureSlideDefaultInstructions;
			hasSetInstructions = true;
		} else {
			await tick();
			setDefaultModelPrompt(selectedModel);
		}
	};
	let reasoningEffortValue: number;
	let reasoningEffortLevels: number[] = [];
	let reasoningEffortLabels: string[] = [];
	let defaultReasoningLabel = 'low';
	$: if (
		assistant?.reasoning_effort !== undefined &&
		assistant?.reasoning_effort !== null &&
		reasoningEffortValue === undefined
	) {
		reasoningEffortValue = assistant.reasoning_effort;
	}
	$: if (
		temperatureValue === undefined &&
		(data.isCreating || assistant?.temperature === undefined || assistant?.temperature === null)
	) {
		if (interactionMode === 'voice') {
			temperatureValue = defaultAudioTemperature;
			_temperatureValue = defaultAudioTemperature;
		} else if (
			interactionMode === 'chat' ||
			interactionMode === 'lecture_video' ||
			interactionMode === 'lecture_slides'
		) {
			temperatureValue = defaultChatTemperature;
			_temperatureValue = defaultChatTemperature;
		}
	}
	$: if (
		reasoningEffortValue === undefined &&
		(data.isCreating ||
			assistant?.reasoning_effort === undefined ||
			assistant?.reasoning_effort === null)
	) {
		reasoningEffortValue = 0;
	}
	const getReasoningEffortLabel = (level: number) => {
		switch (level) {
			case -1:
				return supportsNoneReasoningEffort ? 'none' : 'minimal';
			case 0:
				return 'low';
			case 1:
				return 'medium';
			case 2:
				return 'high';
			default:
				return '';
		}
	};
	$: reasoningEffortLevels =
		selectedModelRecord?.reasoning_effort_levels ??
		(supportsNoneReasoningEffort || supportsMinimalReasoningEffort ? [-1, 0, 1, 2] : [0, 1, 2]);
	$: reasoningEffortLabels = reasoningEffortLevels
		.map(getReasoningEffortLabel)
		.filter((label) => label);
	$: defaultReasoningLabel = reasoningEffortLevels.includes(0)
		? getReasoningEffortLabel(0)
		: getReasoningEffortLabel(reasoningEffortLevels[0] ?? 0);
	$: if (
		supportsReasoning &&
		reasoningEffortLevels.length > 0 &&
		!reasoningEffortLevels.includes(reasoningEffortValue)
	) {
		reasoningEffortValue = getEffectiveReasoningEffort(reasoningEffortValue, reasoningEffortLevels);
	}
	let verbosityValue: number;
	$: if (
		assistant?.verbosity !== undefined &&
		assistant?.verbosity !== null &&
		verbosityValue === undefined
	) {
		verbosityValue = assistant.verbosity;
	}
	$: if (
		verbosityValue === undefined &&
		(data.isCreating || assistant?.verbosity === undefined || assistant?.verbosity === null)
	) {
		verbosityValue = 0;
	}

	let dropdownOpen = false;
	/**
	 * Check if the assistant model supports vision capabilities.
	 */
	const updateSelectedModel = (modelValue: string) => {
		dropdownOpen = false;
		selectedModel = modelValue;
	};

	let modelNodes: { [key: string]: HTMLElement } = {};
	let modelHeaders: { [key: string]: string } = {};

	/**
	 * Determine if a specific field has changed in the form.
	 */
	const checkDirtyField = (
		field: keyof api.CreateAssistantRequest & keyof api.Assistant,
		update: api.CreateAssistantRequest,
		original: api.Assistant | null
	) => {
		const newValue = update[field];
		const oldValue = original?.[field];

		let dirty = true;

		switch (field) {
			case 'name':
				dirty = newValue !== (oldValue || '');
				break;
			case 'description':
				dirty =
					normalizeNewlines((newValue as string | undefined) || '') !==
					normalizeNewlines((oldValue as string) || '');
				break;
			case 'notes':
				dirty =
					normalizeNewlines((newValue as string | undefined) || '') !==
					((oldValue as string) || '');
				break;
			case 'lecture_check_instructions':
				dirty =
					isLectureMode &&
					normalizeNewlines((newValue as string | null) ?? defaultCheckInstructions) !==
						normalizeNewlines(original?.lecture_check_instructions ?? defaultCheckInstructions);
				break;
			case 'instructions':
				dirty =
					normalizeNewlines((newValue as string | undefined) || '') !==
					((oldValue as string) || '');
				break;
			case 'lecture_generation_model':
			case 'lecture_gemini_model':
				dirty = (newValue || null) !== (oldValue || null);
				break;
			case 'model':
				dirty = newValue !== oldValue;
				break;
			case 'temperature':
				dirty =
					newValue !==
					getEffectiveTemperature(
						original?.temperature,
						supportsTemperatureForCurrentReasoning,
						interactionMode === 'voice' ? defaultAudioTemperature : defaultChatTemperature
					);
				break;
			case 'reasoning_effort':
				dirty =
					newValue !==
					(supportsReasoning
						? getEffectiveReasoningEffort(original?.reasoning_effort, reasoningEffortLevels)
						: null);
				break;
			case 'realtime_eagerness':
				dirty =
					interactionMode === 'voice'
						? newValue !== ((oldValue as api.RealtimeEagerness | null) ?? 'auto')
						: false;
				break;
			case 'realtime_vad_mode':
				dirty =
					interactionMode === 'voice'
						? newValue !== ((oldValue as api.RealtimeVadMode | null) ?? 'semantic_vad')
						: false;
				break;
			case 'realtime_vad_threshold':
				dirty = interactionMode === 'voice' ? newValue !== (oldValue ?? 0.5) : false;
				break;
			case 'realtime_vad_prefix_padding_ms':
				dirty = interactionMode === 'voice' ? newValue !== (oldValue ?? 300) : false;
				break;
			case 'realtime_vad_silence_duration_ms':
				dirty = interactionMode === 'voice' ? newValue !== (oldValue ?? 500) : false;
				break;
			case 'realtime_vad_idle_timeout_ms':
				dirty = interactionMode === 'voice' ? newValue !== (oldValue ?? null) : false;
				break;
			case 'realtime_voice':
				dirty =
					interactionMode === 'voice'
						? newValue !== ((oldValue as api.RealtimeVoice | null) ?? 'marin')
						: false;
				break;
			case 'realtime_speed':
				dirty = interactionMode === 'voice' ? newValue !== (oldValue ?? 1.0) : false;
				break;
			case 'realtime_noise_reduction':
				dirty =
					interactionMode === 'voice'
						? newValue !== ((oldValue as api.RealtimeNoiseReduction | null) ?? 'far_field')
						: false;
				break;
			case 'realtime_transcription_model':
				dirty =
					interactionMode === 'voice'
						? newValue !== ((oldValue as api.RealtimeTranscriptionModel | null) ?? 'whisper-1')
						: false;
				break;
			case 'elevenlabs_stability':
				dirty = isLectureMode ? newValue !== (oldValue ?? DEFAULT_ELEVENLABS_STABILITY) : false;
				break;
			case 'elevenlabs_similarity_boost':
				dirty = isLectureMode
					? newValue !== (oldValue ?? DEFAULT_ELEVENLABS_SIMILARITY_BOOST)
					: false;
				break;
			case 'elevenlabs_use_speaker_boost':
				dirty = isLectureMode
					? newValue !== (oldValue ?? DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST)
					: false;
				break;
			case 'elevenlabs_style':
				dirty = isLectureMode ? newValue !== (oldValue ?? DEFAULT_ELEVENLABS_STYLE) : false;
				break;
			case 'elevenlabs_speed':
				dirty = isLectureMode ? newValue !== (oldValue ?? DEFAULT_ELEVENLABS_SPEED) : false;
				break;
			case 'elevenlabs_config':
				dirty = isLectureMode
					? JSON.stringify(newValue) !== JSON.stringify(configForAssistant(assistant))
					: false;
				break;
			case 'published':
				dirty = newValue === undefined ? false : newValue !== !!oldValue;
				break;
			case 'use_latex':
			case 'use_mermaid':
			case 'use_svg':
				dirty =
					interactionMode !== 'voice' &&
					!preventEdits &&
					newValue !== undefined &&
					newValue !== !!oldValue;
				break;
			case 'use_image_descriptions':
				dirty = newValue === undefined ? false : newValue !== !!oldValue;
				break;
			case 'hide_prompt':
				dirty =
					newValue === undefined
						? false
						: (preventEdits ? !!assistant?.hide_prompt : newValue) !== oldValue;
				break;
			case 'disable_prompt_randomization':
			case 'input_moderation_enabled':
				dirty = newValue === undefined ? false : newValue !== !!oldValue;
				break;
			case 'tools':
				dirty = !setsEqual(
					new Set((newValue as api.Tool[]).map((t) => t.type)),
					new Set(initialTools)
				);
				break;
			default:
				dirty = newValue !== oldValue;
		}

		if (dirty) {
			return true;
		}

		return false;
	};

	/**
	 * Check if the form has substantively changed.
	 */
	const findAllDirtyFields = (params: api.CreateAssistantRequest) => {
		// Check if the new params are different from the loaded assistant.
		// If the assistant is brand new, ignore simple checkboxes and dropdowns,
		// and only check text entry fields.
		let fields: Array<keyof api.CreateAssistantRequest & keyof api.Assistant> = data.assistantId
			? [
					'name',
					'description',
					'instructions',
					'notes',
					'interaction_mode',
					'model',
					'lecture_check_instructions',
					'lecture_generation_model',
					'lecture_gemini_model',
					'published',
					'use_latex',
					'use_mermaid',
					'use_svg',
					'use_image_descriptions',
					'hide_prompt',
					'disable_prompt_randomization',
					'input_moderation_enabled',
					'tools',
					'temperature',
					'reasoning_effort',
					'realtime_eagerness',
					'realtime_vad_mode',
					'realtime_vad_threshold',
					'realtime_vad_prefix_padding_ms',
					'realtime_vad_silence_duration_ms',
					'realtime_vad_idle_timeout_ms',
					'realtime_voice',
					'realtime_speed',
					'realtime_noise_reduction',
					'realtime_transcription_model',
					'elevenlabs_config'
				]
			: ['name', 'description', 'instructions', 'lecture_check_instructions'];
		if (
			data.isCreating &&
			isLectureMode &&
			normalizeNewlines(params.instructions || '') ===
				normalizeNewlines(
					isLectureVideoMode ? lectureVideoDefaultInstructions : lectureSlideDefaultInstructions
				)
		) {
			fields = fields.filter((field) => field !== 'instructions');
		}

		const modifiedFields: string[] = [];
		for (const field of fields) {
			if (checkDirtyField(field, params, assistant)) {
				modifiedFields.push(field);
			}
		}

		// Check selected files separately since these are handled differently in the form.
		if (
			!setsEqual(
				new Set($selectedCodeInterpreterFiles),
				new Set(data.selectedCodeInterpreterFiles.map((f) => f.file_id))
			)
		) {
			modifiedFields.push('code interpreter files');
		}
		if (
			!setsEqual(
				new Set($selectedFileSearchFiles),
				new Set(data.selectedFileSearchFiles.map((f) => f.file_id))
			)
		) {
			modifiedFields.push('file search files');
		}
		if (!areMcpServersEqual(mcpServersLocal, data.mcpServers || [])) {
			modifiedFields.push('mcp servers');
		}
		if (avatarFile || removeAvatar) {
			modifiedFields.push('avatar');
		}
		if (convertToNextGen !== null) {
			modifiedFields.push('assistant version');
		}
		const selectedLectureVideoId = selectedLectureVideo?.id ?? null;
		const currentLectureVideoId = currentLectureVideo?.id ?? null;
		if (selectedLectureVideoId !== currentLectureVideoId) {
			modifiedFields.push('lecture video');
		}
		if (
			overwriteManifest &&
			normalizeLectureVideoManifestForCompare(lectureVideoManifestJson) !==
				currentLectureVideoManifestNormalized
		) {
			modifiedFields.push('lecture video manifest');
		}
		if (canGenerateLectureVideoManifest && generationPrompt !== originalGenerationPrompt) {
			modifiedFields.push('generation prompt');
		}
		if (
			canGenerateLectureVideoManifest &&
			videoDescriptionDurationMs !== originalVideoDescriptionDurationMs
		) {
			modifiedFields.push('video description duration');
		}
		if (canRegenerateLectureVideo && regenerateRequested) {
			modifiedFields.push('lecture video generation');
		}
		if (canRegenerateLectureVideo && regenerateAudioRequested) {
			modifiedFields.push('lecture video narration');
		}
		if (overwriteManifest !== originalOverwriteManifest) {
			modifiedFields.push('lecture video manifest mode');
		}
		if (voiceId.trim() !== currentVoiceId.trim()) {
			modifiedFields.push('voice id');
		}
		if (
			isLectureMode &&
			allowLessonTimelineBypass !== (assistant?.allow_lesson_timeline_bypass ?? false)
		) {
			modifiedFields.push('timeline bypass');
		}
		const selectedLectureSlideDeckId = selectedLectureSlideDeck?.id ?? null;
		const currentLectureSlideDeckId = currentLectureSlideDeck?.id ?? null;
		if (selectedLectureSlideDeckId !== currentLectureSlideDeckId) {
			modifiedFields.push('lecture slides');
		}
		if (lectureSlidePagesChanged) {
			modifiedFields.push('lecture slide content');
		}
		if (lectureSlideQuestionsChanged) {
			modifiedFields.push('lecture slide questions');
		}
		if (lectureSlideContentJsonDirty) {
			modifiedFields.push('lecture slide content JSON');
		}
		if (lectureSlideAdditionalContextFilesChanged) {
			modifiedFields.push('lecture slide context files');
		}
		if (slideGenerationPromptChanged) {
			modifiedFields.push('question generation prompt');
		}
		if (slideNarrationPromptChanged) {
			modifiedFields.push('narration prompt');
		}
		if (regenerateSlideNarrationRequested) {
			modifiedFields.push('lecture slide narration');
		}
		if (regenerateSlideQuestionsRequested) {
			modifiedFields.push('lecture slide questions');
		}
		if (regenerateSlideAudioRequested) {
			modifiedFields.push('lecture slide audio');
		}

		return modifiedFields;
	};

	type AssistantFormRequest = api.CreateAssistantRequest &
		api.UpdateAssistantRequest & {
			lecture_video_id?: number;
			lecture_video_manifest?: api.LectureVideoManifest;
			lecture_slide_deck_id?: number;
			lecture_slide_page_notes?: api.LectureSlidePageNotes[];
			lecture_slide_content_items?: api.LectureSlideContentItemInput[];
			lecture_slide_questions?: api.LectureSlideQuestionInput[];
			voice_id?: string;
		};

	/**
	 * Parse data from the assistants form into API request params.
	 */
	const parseFormData = (form: HTMLFormElement): AssistantFormRequest => {
		const formData = new FormData(form);
		const body = Object.fromEntries(formData.entries());
		const includeTooling = !isLectureMode;

		const tools: api.Tool[] = [];
		const fileSearchCodeInterpreterUnusedFiles: number[] = [];
		if (
			includeTooling &&
			fileSearchToolSelect &&
			supportsFileSearch &&
			!lowestReasoningDisablesTools
		) {
			tools.push({ type: 'file_search' });
		} else {
			fileSearchCodeInterpreterUnusedFiles.push(...allFSPrivateFiles.map((f) => f.id));
		}
		if (
			includeTooling &&
			codeInterpreterToolSelect &&
			supportsCodeInterpreter &&
			!lowestReasoningDisablesTools
		) {
			tools.push({ type: 'code_interpreter' });
		} else {
			fileSearchCodeInterpreterUnusedFiles.push(...allCIPrivateFiles.map((f) => f.id));
		}
		const selectedLectureSlideContextIds = new Set(
			lectureSlideAdditionalContextFiles.map((file) => file.id)
		);
		const removedPersistedLectureSlideContextFiles = isLectureSlideMode
			? (currentLectureSlideDeck?.additional_context_files || [])
					.filter((file) => !selectedLectureSlideContextIds.has(file.id))
					.map((file) => file.file_object_id)
			: [];

		const lectureSlideAdditionalContextUnusedFiles = lectureSlideAdditionalContextUploadedFiles
			.filter((file) => !isLectureSlideMode || !selectedLectureSlideContextIds.has(file.id))
			.map((file) => file.file_object_id);

		if (
			webSearchToolSelect &&
			supportsWebSearch &&
			!lowestReasoningDisablesTools &&
			((data.isCreating && !createClassicAssistant) || assistantVersion === 3)
		) {
			tools.push({ type: 'web_search' });
		}
		let mcpServersForRequest: MCPServerToolInput[] = [];

		if (
			includeTooling &&
			mcpServerToolSelect &&
			supportsMCPServer &&
			!lowestReasoningDisablesTools &&
			((data.isCreating && !createClassicAssistant) || assistantVersion === 3)
		) {
			tools.push({ type: 'mcp_server' });
			mcpServersForRequest = mcpServersLocal.map(cleanMcpServerForRequest);
		}
		const params = {
			name: preventEdits ? assistant?.name || '' : assistantName,
			interaction_mode: interactionMode,
			description: preventEdits ? assistant?.description || '' : normalizeNewlines(description),
			instructions: preventEdits ? assistant?.instructions || '' : normalizeNewlines(instructions),
			notes: preventEdits ? assistant?.notes || '' : normalizeNewlines(notes),
			model: selectedModel,
			lecture_check_instructions: isLectureMode
				? normalizeNewlines(lectureCheckInstructions)
				: undefined,
			lecture_generation_model: isLectureSlideMode ? lectureGenerationModel || null : undefined,
			lecture_gemini_model: isLectureVideoMode ? lectureGeminiModel.trim() || null : undefined,
			tools,
			code_interpreter_file_ids:
				includeTooling &&
				supportsCodeInterpreter &&
				!lowestReasoningDisablesTools &&
				codeInterpreterToolSelect
					? $selectedCodeInterpreterFiles
					: [],
			file_search_file_ids:
				includeTooling &&
				supportsFileSearch &&
				!lowestReasoningDisablesTools &&
				fileSearchToolSelect
					? $selectedFileSearchFiles
					: [],
			temperature: supportsTemperatureForCurrentReasoning ? temperatureValue : null,
			reasoning_effort: supportsReasoning ? reasoningEffortValue : null,
			verbosity: supportsVerbosity ? verbosityValue : null,
			realtime_eagerness:
				interactionMode === 'voice'
					? realtimeEagernessValue
					: (assistant?.realtime_eagerness ?? undefined),

			realtime_vad_mode:
				interactionMode === 'voice'
					? realtimeVadModeValue
					: (assistant?.realtime_vad_mode ?? undefined),

			realtime_vad_threshold:
				interactionMode === 'voice'
					? realtimeVadThresholdValue
					: (assistant?.realtime_vad_threshold ?? undefined),

			realtime_vad_prefix_padding_ms:
				interactionMode === 'voice'
					? Math.round(realtimeVadPrefixPaddingSecondsValue * 1000)
					: (assistant?.realtime_vad_prefix_padding_ms ?? undefined),

			realtime_vad_silence_duration_ms:
				interactionMode === 'voice'
					? Math.round(realtimeVadSilenceDurationSecondsValue * 1000)
					: (assistant?.realtime_vad_silence_duration_ms ?? undefined),

			realtime_vad_idle_timeout_ms:
				interactionMode === 'voice'
					? realtimeVadIdleTimeoutSecondsValue === null
						? null
						: Math.round(realtimeVadIdleTimeoutSecondsValue * 1000)
					: (assistant?.realtime_vad_idle_timeout_ms ?? undefined),

			realtime_voice:
				interactionMode === 'voice' ? realtimeVoiceValue : (assistant?.realtime_voice ?? undefined),

			realtime_speed:
				interactionMode === 'voice' ? realtimeSpeedValue : (assistant?.realtime_speed ?? undefined),

			realtime_noise_reduction:
				interactionMode === 'voice'
					? realtimeNoiseReductionValue
					: (assistant?.realtime_noise_reduction ?? undefined),

			realtime_transcription_model:
				interactionMode === 'voice'
					? realtimeTranscriptionModelValue
					: (assistant?.realtime_transcription_model ?? undefined),
			elevenlabs_stability: isLectureMode
				? elevenlabsStabilityValue
				: (assistant?.elevenlabs_stability ?? undefined),
			elevenlabs_similarity_boost: isLectureMode
				? elevenlabsSimilarityBoostValue
				: (assistant?.elevenlabs_similarity_boost ?? undefined),
			elevenlabs_use_speaker_boost: isLectureMode
				? elevenlabsUseSpeakerBoostValue
				: (assistant?.elevenlabs_use_speaker_boost ?? undefined),
			elevenlabs_style: isLectureMode
				? elevenlabsStyleValue
				: (assistant?.elevenlabs_style ?? undefined),
			elevenlabs_speed: isLectureMode
				? elevenlabsSpeedValue
				: (assistant?.elevenlabs_speed ?? undefined),
			elevenlabs_config: isLectureMode ? currentElevenLabsConfig() : undefined,
			lecture_video_id: isLectureVideoMode ? (selectedLectureVideo?.id ?? undefined) : undefined,
			lecture_slide_deck_id: isLectureSlideMode
				? (selectedLectureSlideDeck?.id ?? undefined)
				: undefined,
			lecture_slide_page_notes: isLectureSlideMode
				? lectureSlidePageDrafts.map(lectureSlideDraftToPageNotes)
				: undefined,
			lecture_slide_content_items: isLectureSlideMode
				? lectureSlidePageDrafts.map(lectureSlideDraftToContentItem)
				: undefined,
			lecture_slide_additional_context_file_ids: isLectureSlideMode
				? lectureSlideAdditionalContextFiles.map((file) => file.id)
				: undefined,
			lecture_slide_additional_context_file_metadata: isLectureSlideMode
				? lectureSlideAdditionalContextFiles.map(lectureSlideContextFileMetadataSignature)
				: undefined,
			lecture_slide_questions: isLectureSlideMode
				? lectureSlideQuestionDrafts.map(lectureSlideQuestionDraftToInput)
				: undefined,
			voice_id: isLectureMode ? voiceId.trim() : undefined,
			generation_prompt: isLectureVideoMode
				? generationPrompt
				: isLectureSlideMode
					? slideGenerationPrompt
					: undefined,
			narration_prompt: isLectureSlideMode ? slideNarrationPrompt : undefined,
			video_description_duration_ms: isLectureVideoMode ? videoDescriptionDurationMs : undefined,
			overwrite_manifest: isLectureVideoMode ? overwriteManifest : undefined,
			published: body.published?.toString() === 'on',
			use_latex: isLectureMode ? true : interactionMode === 'chat' && useLatex,
			use_mermaid: isLectureMode ? true : interactionMode === 'chat' && useMermaid,
			use_svg: isLectureMode ? true : interactionMode === 'chat' && useSvg,
			use_image_descriptions: isLectureMode
				? (assistant?.use_image_descriptions ?? false)
				: isUsingClassicAssistantVersion && body.use_image_descriptions?.toString() === 'on',
			hide_prompt: isLectureMode
				? (assistant?.hide_prompt ?? true)
				: body.hide_prompt?.toString() === 'on',
			assistant_should_message_first: assistantShouldMessageFirst,
			allow_lesson_timeline_bypass: isLectureMode ? allowLessonTimelineBypass : undefined,
			create_classic_assistant: createClassicAssistant,
			deleted_private_files: [
				...new Set([
					...$trashPrivateFileIds,
					...fileSearchCodeInterpreterUnusedFiles,
					...removedPersistedLectureSlideContextFiles,
					...lectureSlideAdditionalContextUnusedFiles
				])
			],
			should_record_user_information: shouldRecordNameOrVoice,
			prevent_user_thread_deletion: preventUserThreadDeletion,
			disable_prompt_randomization: disablePromptRandomization,
			allow_user_file_uploads: allowUserFileUploads,
			allow_user_image_uploads: allowUserImageUploads,
			input_moderation_enabled: isLectureMode && inputMonitoringEnabled,
			hide_reasoning_summaries: hideReasoningSummaries,
			hide_file_search_result_quotes: hideFileSearchDocumentNames
				? true
				: hideFileSearchResultQuotes,
			hide_file_search_document_names: hideFileSearchDocumentNames,
			hide_file_search_queries: hideFileSearchQueries,
			hide_web_search_sources: hideWebSearchActions ? true : hideWebSearchSources,
			hide_web_search_actions: hideWebSearchActions,
			hide_code_interpreter_code: hideCodeInterpreterCode,
			hide_code_interpreter_output: hideCodeInterpreterOutput,
			mcp_servers: mcpServersForRequest,
			hide_mcp_server_call_details: hideMCPServerCallDetails,
			convert_to_next_gen:
				!data.isCreating && convertToNextGen !== null ? convertToNextGen : undefined
		};
		return params;
	};

	const deletePrivateFiles = async (fileIds: number[]) => {
		const deletePromises = fileIds.map((fileId) =>
			api.deleteUserFile(fetch, data.class.id, data.me.user!.id, fileId)
		);
		const results = await Promise.all(deletePromises);

		let errorMessage = '';
		results.forEach((result) => {
			if (result.$status >= 300) {
				errorMessage += `Warning: Couldn't delete a private file: ${result.detail}\n`;
			}
		});
		if (errorMessage) {
			sadToast(errorMessage);
		}
	};

	const deleteLectureVideoDraftById = async (lectureVideoId: number) => {
		const response =
			data.isCreating || !data.assistantId
				? await api.deleteLectureVideo(fetch, data.class.id, lectureVideoId)
				: await api.deleteAssistantLectureVideo(
						fetch,
						data.class.id,
						data.assistantId,
						lectureVideoId
					);
		if (response.$status >= 300) {
			throw new Error(response.detail || 'Unknown error');
		}
		lectureVideoDraftIds.delete(lectureVideoId);
	};

	const cleanupLectureVideoDrafts = async () => {
		const ids = [...lectureVideoDraftIds.values()];
		if (ids.length === 0) {
			return;
		}
		await Promise.all(
			ids.map(async (lectureVideoId) => {
				try {
					await deleteLectureVideoDraftById(lectureVideoId);
				} catch (error) {
					sadToast(
						`Could not clean up lecture video draft ${lectureVideoId}:\n${
							error instanceof Error ? error.message : 'Unknown error'
						}`
					);
				}
			})
		);
	};

	const deleteLectureSlideMediaUploadById = async (mediaId: number) => {
		const response = await api.deleteLectureSlideMedia(
			fetch,
			data.class.id,
			mediaId,
			data.isCreating ? null : data.assistantId
		);
		const expanded = api.expandResponse(response);
		if (expanded.error) {
			throw new Error(expanded.error.detail || 'Unknown error');
		}
		lectureSlideUploadedMediaIds.delete(mediaId);
	};

	const cleanupLectureSlideMediaUploads = async (
		mediaIds = [...lectureSlideUploadedMediaIds.values()]
	) => {
		const results = await Promise.all(
			mediaIds.map(async (mediaId) => {
				try {
					await deleteLectureSlideMediaUploadById(mediaId);
					return true;
				} catch (error) {
					sadToast(
						`Could not clean up lecture slide media ${mediaId}:\n${formatErrorMessage(
							error,
							'Unknown error'
						)}`
					);
					return false;
				}
			})
		);
		return results.every(Boolean);
	};

	const waitForLectureSlideMediaUploads = async () => {
		while (lectureSlideMediaUploadTasks.size > 0) {
			await Promise.all([...lectureSlideMediaUploadTasks]);
		}
	};

	const uploadLectureVideoDraft = async (file: File) => {
		uploadingLectureVideo = true;
		try {
			const previousDraftId =
				selectedLectureVideo && lectureVideoDraftIds.has(selectedLectureVideo.id)
					? selectedLectureVideo.id
					: null;

			const uploadInfo =
				data.isCreating || !data.assistantId
					? api.uploadLectureVideo(fetch, data.class.id, file)
					: api.uploadAssistantLectureVideo(fetch, data.class.id, data.assistantId, file);
			let uploadedLectureVideo;
			try {
				uploadedLectureVideo = await uploadInfo.promise;
			} catch (error) {
				const detail =
					typeof error === 'object' &&
					error !== null &&
					'error' in error &&
					typeof error.error === 'object' &&
					error.error !== null &&
					'detail' in error.error &&
					typeof error.error.detail === 'string'
						? error.error.detail
						: error instanceof Error
							? error.message
							: 'Unknown error';
				sadToast(`Could not upload lecture video:\n${detail}`);
				return;
			}
			if ('error' in uploadedLectureVideo) {
				sadToast(
					`Could not upload lecture video:\n${uploadedLectureVideo.error.detail || 'Unknown error'}`
				);
				return;
			}
			lectureVideoDraftIds.add(uploadedLectureVideo.id);
			selectedLectureVideo = uploadedLectureVideo;

			if (previousDraftId !== null && previousDraftId !== uploadedLectureVideo.id) {
				try {
					await deleteLectureVideoDraftById(previousDraftId);
				} catch (error) {
					console.error('Could not delete previous lecture video draft', {
						lectureVideoId: previousDraftId,
						error
					});
				}
			}

			happyToast('Lecture video uploaded');
		} catch (error) {
			sadToast(
				`Could not upload lecture video:\n${
					error instanceof Error ? error.message : 'Unknown error'
				}`
			);
		} finally {
			uploadingLectureVideo = false;
		}
	};

	const handleLectureVideoFileChange = async (event: Event) => {
		const target = event.target as HTMLInputElement;
		const file = target.files?.[0];
		if (!file) {
			return;
		}
		await uploadLectureVideoDraft(file);
		target.value = '';
	};

	const uploadLectureSlideDraft = async (file: File) => {
		uploadingLectureSlides = true;
		try {
			const uploadInfo =
				data.isCreating || !data.assistantId
					? api.uploadLectureSlides(fetch, data.class.id, file)
					: api.uploadAssistantLectureSlides(fetch, data.class.id, data.assistantId, file);
			let uploadedLectureSlides;
			try {
				uploadedLectureSlides = await uploadInfo.promise;
			} catch (error) {
				const detail =
					typeof error === 'object' &&
					error !== null &&
					'error' in error &&
					typeof error.error === 'object' &&
					error.error !== null &&
					'detail' in error.error &&
					typeof error.error.detail === 'string'
						? error.error.detail
						: error instanceof Error
							? error.message
							: 'Unknown error';
				sadToast(`Could not upload lecture slides:\n${detail}`);
				return;
			}
			if ('error' in uploadedLectureSlides) {
				sadToast(
					`Could not upload lecture slides:\n${uploadedLectureSlides.error.detail || 'Unknown error'}`
				);
				return;
			}
			lectureSlideDraftIds.add(uploadedLectureSlides.id);
			await waitForLectureSlideMediaUploads();
			await cleanupLectureSlideMediaUploads();
			selectedLectureSlideDeck = uploadedLectureSlides;
			lectureSlidePageDrafts = Array.from(
				{ length: uploadedLectureSlides.slide_count },
				(_, position) => ({
					id: -(position + 1),
					position,
					content_kind: 'slide' as const,
					source_page_number: position,
					user_notes: '',
					narration_text: ''
				})
			);
			lectureSlideQuestionDrafts = [];
			const uploadedContextFileObjectIds = uploadedLectureSlideContextFileObjectIds();
			const discardedUploadedContextFiles = lectureSlideAdditionalContextFiles.filter((file) =>
				uploadedContextFileObjectIds.has(file.file_object_id)
			);
			if (discardedUploadedContextFiles.length > 0) {
				$trashPrivateFileIds = [
					...$trashPrivateFileIds,
					...discardedUploadedContextFiles.map((file) => file.file_object_id)
				];
			}
			lectureSlideAdditionalContextFiles = [];
			selectedLectureSlideQuestionClientId = null;
			hasSetLectureSlideQuestionDrafts = true;
			selectedLectureSlidePosition = 0;
			happyToast('Lecture slides uploaded');
		} catch (error) {
			sadToast(
				`Could not upload lecture slides:\n${
					error instanceof Error ? error.message : 'Unknown error'
				}`
			);
		} finally {
			uploadingLectureSlides = false;
		}
	};

	const handleLectureSlideFileChange = async (event: Event) => {
		const target = event.target as HTMLInputElement;
		const file = target.files?.[0];
		if (!file) {
			return;
		}
		await uploadLectureSlideDraft(file);
		target.value = '';
	};

	const openLectureSlideMediaPicker = (insertIndex: number) => {
		lectureSlideMediaReplaceId = null;
		lectureSlideMediaInput.multiple = true;
		lectureSlideMediaInsertIndex = insertIndex;
		lectureSlideMediaInput?.click();
	};

	const openLectureSlideReplacementPicker = () => {
		if (!selectedLectureSlidePage || uploadingLectureSlideMedia) return;
		lectureSlideMediaReplaceId = selectedLectureSlidePage.id;
		lectureSlideMediaInsertIndex = selectedLectureSlidePage.position;
		lectureSlideMediaInput.multiple = false;
		lectureSlideMediaInput.click();
	};

	const insertLectureSlideMediaDraft = (
		media: api.LectureSlideMediaUpload,
		previewUrl: string,
		insertIndex: number
	) => {
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) => ({
			...question,
			slide_position:
				question.slide_position >= insertIndex
					? question.slide_position + 1
					: question.slide_position
		}));
		lectureSlideUploadedMediaIds.add(media.id);
		const nextPages = [...lectureSlidePageDrafts];
		nextPages.splice(insertIndex, 0, {
			id: -1_000_000 - media.id,
			position: insertIndex,
			content_kind: media.content_kind,
			video_muted: media.content_kind === 'video' && !media.has_audio,
			media_has_audio: media.has_audio,
			media_stored_object_id: media.id,
			media_url: previewUrl,
			media_content_type: media.content_type,
			media_filename: media.filename,
			media_duration_ms: media.duration_ms,
			media_width_px: media.width_px,
			media_height_px: media.height_px,
			user_notes: '',
			narration_text: ''
		});
		lectureSlidePageDrafts = nextPages.map((page, position) => ({ ...page, position }));
		selectedLectureSlidePosition = insertIndex;
		selectedLectureSlideQuestionClientId = null;
	};

	const handleLectureSlideMediaFileChange = async (event: Event) => {
		const target = event.target as HTMLInputElement;
		const files = Array.from(target.files || []);
		target.value = '';
		if (!files.length) return;
		let replaceId = lectureSlideMediaReplaceId;
		lectureSlideMediaReplaceId = null;
		const replacing = replaceId !== null;
		let replacementPosition: number | null = null;
		const uploadTask = (async () => {
			uploadingLectureSlideMedia = true;
			try {
				let insertIndex = lectureSlideMediaInsertIndex;
				for (const file of files) {
					const upload = api.uploadLectureSlideMedia(
						fetch,
						data.class.id,
						file,
						data.isCreating ? null : data.assistantId
					);
					const result = await upload.promise;
					if (api.isFileUploadFailure(result)) {
						throw new Error(result.error.detail || 'Could not upload media.');
					}
					const mediaPages = 'pages' in result ? result.pages : [result];
					for (const media of mediaPages) lectureSlideUploadedMediaIds.add(media.id);
					for (const media of mediaPages) {
						const mediaPath = data.isCreating
							? `class/${data.class.id}/lecture-slides/media/${media.id}`
							: `class/${data.class.id}/assistant/${data.assistantId}/lecture-slides/media/${media.id}`;
						const previewUrl =
							'pages' in result
								? api.withMediaAuthQuery(api.fullPath(mediaPath))
								: URL.createObjectURL(file);
						if (replaceId !== null) {
							const previous = lectureSlidePageDrafts.find((page) => page.id === replaceId);
							if (!previous) throw new Error('The slide to replace is no longer available.');
							insertIndex = previous.position;
							replacementPosition = previous.position;
							lectureSlidePageDrafts = lectureSlidePageDrafts.map((page) =>
								page.id === replaceId ? replaceLectureSlideVisual(page, media, previewUrl) : page
							);
							if (
								previous.media_stored_object_id != null &&
								lectureSlideUploadedMediaIds.has(previous.media_stored_object_id)
							) {
								await cleanupLectureSlideMediaUploads([previous.media_stored_object_id]);
							}
							selectedLectureSlidePosition = insertIndex;
							selectedLectureSlideQuestionClientId = null;
							replaceId = null;
						} else {
							insertLectureSlideMediaDraft(media, previewUrl, insertIndex);
						}
						insertIndex += 1;
					}
				}
				if (replacementPosition !== null) selectedLectureSlidePosition = replacementPosition;
				happyToast(replacing ? 'Slide replaced' : 'Material added');
			} catch (error) {
				sadToast(
					`Could not add lecture slide media:\n${formatErrorMessage(error, 'Unknown error')}`
				);
			}
		})();
		lectureSlideMediaUploadTasks.add(uploadTask);
		try {
			await uploadTask;
		} finally {
			lectureSlideMediaUploadTasks.delete(uploadTask);
			uploadingLectureSlideMedia = lectureSlideMediaUploadTasks.size > 0;
		}
	};

	const removeLectureSlideMedia = async (position: number) => {
		const page = lectureSlidePageDrafts.find((item) => item.position === position);
		if (!page || lectureSlidePageDrafts.length <= 1) return;
		if (
			page.media_stored_object_id != null &&
			lectureSlideUploadedMediaIds.has(page.media_stored_object_id)
		) {
			await cleanupLectureSlideMediaUploads([page.media_stored_object_id]);
		}
		lectureSlidePageDrafts = lectureSlidePageDrafts
			.filter((item) => item.position !== position)
			.map((item, nextPosition) => ({ ...item, position: nextPosition }));
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts
			.filter((question) => question.slide_position !== position)
			.map((question) => ({
				...question,
				slide_position:
					question.slide_position > position ? question.slide_position - 1 : question.slide_position
			}));
		selectedLectureSlidePosition = Math.min(
			position,
			Math.max(lectureSlidePageDrafts.length - 1, 0)
		);
		selectedLectureSlideQuestionClientId = null;
	};

	const reorderLectureSlideContent = (fromPosition: number, toPosition: number) => {
		if (fromPosition === toPosition) return;
		const previous = [...lectureSlidePageDrafts].sort((a, b) => a.position - b.position);
		const moved = previous.splice(fromPosition, 1)[0];
		if (!moved) return;
		previous.splice(toPosition, 0, moved);
		const newPositionById = new Map(previous.map((page, position) => [page.id, position]));
		const oldPageIdByPosition = new Map(
			lectureSlidePageDrafts.map((page) => [page.position, page.id])
		);
		lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) => {
			const pageId = oldPageIdByPosition.get(question.slide_position);
			return {
				...question,
				slide_position:
					pageId == null ? question.slide_position : (newPositionById.get(pageId) ?? 0)
			};
		});
		lectureSlidePageDrafts = previous.map((page, position) => ({ ...page, position }));
		selectedLectureSlidePosition = newPositionById.get(moved.id) ?? toPosition;
		selectedLectureSlideQuestionClientId = null;
	};

	const uploadLectureSlideAdditionalContextFiles = async (files: FileList | File[]) => {
		const selectedFiles = Array.from(files);
		if (selectedFiles.length === 0) {
			return;
		}
		uploadingLectureSlideContext = true;
		lectureSlideContextUploadProgress = 0;
		try {
			for (const file of selectedFiles) {
				if (!lectureSlideAdditionalContextFileFilter(file)) {
					sadToast(`Could not upload ${file.name}:\nFile type is not supported.`);
					continue;
				}
				if (file.size >= lectureSlideOpenAIInputFileMaxBytes) {
					sadToast(
						`Could not upload ${file.name}:\nEach file must be under ${lectureSlideOpenAIInputFileMaxLabel}.`
					);
					continue;
				}
				const currentTotal =
					(selectedLectureSlideDeck?.size || 0) +
					lectureSlideAdditionalContextFiles.reduce((total, item) => total + item.size, 0);
				if (currentTotal + file.size >= lectureSlideOpenAIInputFileMaxBytes) {
					sadToast(
						`Could not upload ${file.name}:\nThe slide PDF and additional context files must total under ${lectureSlideOpenAIInputFileMaxLabel}.`
					);
					continue;
				}
				const uploadInfo =
					data.isCreating || !data.assistantId
						? api.uploadLectureSlideAdditionalContextFile(fetch, data.class.id, file, {
								onProgress: (progress) => {
									lectureSlideContextUploadProgress = progress;
								}
							})
						: api.uploadAssistantLectureSlideAdditionalContextFile(
								fetch,
								data.class.id,
								data.assistantId,
								file,
								{
									onProgress: (progress) => {
										lectureSlideContextUploadProgress = progress;
									}
								}
							);
				let uploadedContextFile;
				try {
					uploadedContextFile = await uploadInfo.promise;
				} catch (error) {
					const detail =
						typeof error === 'object' &&
						error !== null &&
						'error' in error &&
						typeof error.error === 'object' &&
						error.error !== null &&
						'detail' in error.error &&
						typeof error.error.detail === 'string'
							? error.error.detail
							: error instanceof Error
								? error.message
								: 'Unknown error';
					sadToast(`Could not upload ${file.name}:\n${detail}`);
					continue;
				}
				if ('error' in uploadedContextFile) {
					sadToast(
						`Could not upload ${file.name}:\n${uploadedContextFile.error.detail || 'Unknown error'}`
					);
					continue;
				}
				const taggedContextFile = {
					...uploadedContextFile,
					...defaultLectureSlideContextFileMetadata(uploadedContextFile.filename)
				};
				lectureSlideAdditionalContextFiles = [
					...lectureSlideAdditionalContextFiles,
					taggedContextFile
				];
				lectureSlideAdditionalContextUploadedFiles = [
					...lectureSlideAdditionalContextUploadedFiles,
					taggedContextFile
				];
			}
		} finally {
			uploadingLectureSlideContext = false;
			lectureSlideContextUploadProgress = 0;
		}
	};

	const handleLectureSlideAdditionalContextFileChange = async (event: Event) => {
		const target = event.target as HTMLInputElement;
		if (!target.files?.length) {
			return;
		}
		const selectedFiles = Array.from(target.files);
		target.value = '';
		await uploadLectureSlideAdditionalContextFiles(selectedFiles);
	};

	const updateLectureSlideAdditionalContextFile = (
		contextFileId: number,
		changes: Partial<api.LectureSlideAdditionalContextFileSummary>
	) => {
		const applyChanges = (file: api.LectureSlideAdditionalContextFileSummary) =>
			file.id === contextFileId ? { ...file, ...changes } : file;
		lectureSlideAdditionalContextFiles = lectureSlideAdditionalContextFiles.map(applyChanges);
		lectureSlideAdditionalContextUploadedFiles =
			lectureSlideAdditionalContextUploadedFiles.map(applyChanges);
	};

	const openLectureSlideContextInstructions = (contextFileId: number) => {
		lectureSlideContextInstructionsFileId = contextFileId;
		lectureSlideContextInstructionsModalOpen = true;
	};

	const saveLectureSlideContextInstructions = (usage_note: string) => {
		if (lectureSlideContextInstructionsFileId !== null) {
			updateLectureSlideAdditionalContextFile(lectureSlideContextInstructionsFileId, {
				usage_note
			});
		}
		lectureSlideContextInstructionsFileId = null;
	};

	const cancelLectureSlideContextInstructions = () => {
		lectureSlideContextInstructionsFileId = null;
	};

	const removeLectureSlideAdditionalContextFile = (contextFileId: number) => {
		const contextFile = lectureSlideAdditionalContextFiles.find(
			(file) => file.id === contextFileId
		);
		if (contextFile && uploadedLectureSlideContextFileObjectIds().has(contextFile.file_object_id)) {
			$trashPrivateFileIds = [...$trashPrivateFileIds, contextFile.file_object_id];
		}
		lectureSlideAdditionalContextFiles = lectureSlideAdditionalContextFiles.filter(
			(file) => file.id !== contextFileId
		);
	};

	const setLectureSlideVideoMuted = (position: number, videoMuted: boolean) => {
		lectureSlidePageDrafts = lectureSlidePageDrafts.map((page) =>
			page.position === position ? { ...page, video_muted: videoMuted, narration_text: '' } : page
		);
	};

	const updateLectureSlidePageDraft = (
		position: number,
		field: 'user_notes' | 'narration_text',
		value: string
	) => {
		const existing = lectureSlidePageDrafts.find((page) => page.position === position);
		if (!existing) return;
		lectureSlidePageDrafts = [
			...lectureSlidePageDrafts.filter((page) => page.position !== position),
			{ ...existing, [field]: value }
		].sort((left, right) => left.position - right.position);
	};

	const syncLectureSlideSummary = (summary: api.LectureSlideSummary) => {
		currentLectureSlideDeck = { ...(currentLectureSlideDeck || summary), ...summary };
		if (selectedLectureSlideDeck?.id === summary.id) {
			selectedLectureSlideDeck = { ...selectedLectureSlideDeck, ...summary };
		}
	};

	$: canRefreshCurrentLectureSlideStatus =
		!data.isCreating &&
		!!data.assistantId &&
		!!currentLectureSlideDeck &&
		selectedLectureSlideDeck?.id === currentLectureSlideDeck.id;

	const refreshAssistantLectureSlideStatus = async () => {
		if (
			data.isCreating ||
			!data.assistantId ||
			!currentLectureSlideDeck ||
			refreshingLectureSlideStatus
		) {
			return;
		}

		refreshingLectureSlideStatus = true;
		try {
			const response = await api.getAssistantLectureSlideConfig(
				fetch,
				data.class.id,
				data.assistantId
			);
			const expanded = api.expandResponse(response);
			if (expanded.error || !expanded.data?.lecture_slide_deck) {
				sadToast(
					`Could not refresh lecture slide status:\n${expanded.error?.detail || 'Unknown error'}`
				);
				return;
			}

			syncLectureSlideSummary(expanded.data.lecture_slide_deck);
			data.lectureSlideConfig = expanded.data;
			lectureSlidePageDrafts = lectureSlidePagesToDrafts(
				expanded.data.pages,
				expanded.data.lecture_slide_deck.slide_count
			);
			hydrateLectureSlideQuestionDrafts(expanded.data.question_drafts || []);
		} finally {
			refreshingLectureSlideStatus = false;
		}
	};

	const retryLectureSlideProcessing = async () => {
		if (data.isCreating || !data.assistantId || !currentLectureSlideDeck) {
			return;
		}

		let response;
		try {
			response = await api.retryAssistantLectureSlides(fetch, data.class.id, data.assistantId);
		} catch (error) {
			sadToast(
				`Could not retry lecture slide processing:\n${
					error instanceof Error ? error.message : error?.toString() || 'Unknown error'
				}`
			);
			return;
		}
		const expanded = api.expandResponse(response);
		if (expanded.error || !expanded.data) {
			sadToast(
				`Could not retry lecture slide processing:\n${expanded.error?.detail || 'Unknown error'}`
			);
			return;
		}

		syncLectureSlideSummary(expanded.data);
		void refreshAssistantLectureSlideStatus();
		happyToast('Lecture slide processing retried');
	};

	const syncLectureVideoSummary = (summary: api.LectureVideoSummary) => {
		currentLectureVideo = { ...(currentLectureVideo || summary), ...summary };
		if (selectedLectureVideo?.id === summary.id) {
			selectedLectureVideo = { ...selectedLectureVideo, ...summary };
		}
	};
	const syncManifestGenerationStatus = (status: api.LectureVideoProcessingRunSummary) => {
		if (!data.lectureVideoConfig) {
			return;
		}
		data.lectureVideoConfig = {
			...data.lectureVideoConfig,
			manifest_generation_status: status
		};
	};
	$: canRefreshCurrentLectureVideoStatus =
		!data.isCreating &&
		!!data.assistantId &&
		!!currentLectureVideo &&
		selectedLectureVideo?.id === currentLectureVideo.id;

	const refreshAssistantLectureVideoStatus = async () => {
		if (
			data.isCreating ||
			!data.assistantId ||
			!currentLectureVideo ||
			refreshingLectureVideoStatus
		) {
			return;
		}

		refreshingLectureVideoStatus = true;
		try {
			let response;
			try {
				response = await api.getAssistantLectureVideoConfig(fetch, data.class.id, data.assistantId);
			} catch (error) {
				sadToast(
					`Could not refresh lecture video status:\n${
						error instanceof Error ? error.message : error?.toString() || 'Unknown error'
					}`
				);
				return;
			}
			const expanded = api.expandResponse(response);
			if (expanded.error || !expanded.data?.lecture_video) {
				sadToast(
					`Could not refresh lecture video status:\n${expanded.error?.detail || 'Unknown error'}`
				);
				return;
			}

			syncLectureVideoSummary(expanded.data.lecture_video);
			data.lectureVideoConfig = expanded.data;
			if (expanded.data.lecture_video_manifest) {
				lectureVideoManifestJson = stringifyLectureVideoManifest(
					expanded.data.lecture_video_manifest
				);
			}
		} finally {
			refreshingLectureVideoStatus = false;
		}
	};

	const retryLectureVideoProcessing = async () => {
		if (data.isCreating || !data.assistantId || !currentLectureVideo) {
			return;
		}

		let response;
		try {
			response = await api.retryAssistantLectureVideo(fetch, data.class.id, data.assistantId);
		} catch (error) {
			sadToast(
				`Could not retry lecture video processing:\n${
					error instanceof Error ? error.message : error?.toString() || 'Unknown error'
				}`
			);
			return;
		}
		const expanded = api.expandResponse(response);
		if (expanded.error || !expanded.data) {
			sadToast(
				`Could not retry lecture video processing:\n${expanded.error?.detail || 'Unknown error'}`
			);
			return;
		}

		syncLectureVideoSummary(expanded.data);
		if (lastManifestRunFailed) {
			syncManifestGenerationStatus({ state: 'queued' });
			void refreshAssistantLectureVideoStatus();
		}
		happyToast('Lecture video processing retried');
	};

	const validateLectureVideoVoice = async (
		component: ElevenLabsComponent = isLectureSlideMode ? 'narration' : 'knowledge_check'
	) => {
		const trimmedVoiceId = voiceId.trim();
		if (!trimmedVoiceId) {
			sadToast('Please provide a voice ID before validating.');
			return;
		}

		validatingVoiceId = true;
		validatingVoiceComponent = component;
		voiceValidationError = '';
		voiceSampleAudioSrc = '';
		voiceSampleText = '';
		try {
			const profile = profileForComponent(component);
			const response = await api.validateLectureVideoVoice(
				fetch,
				data.class.id,
				{ voice_id: trimmedVoiceId, elevenlabs_profile: profile },
				data.isCreating ? undefined : (data.assistantId ?? undefined)
			);

			if (api.isErrorResponse(response)) {
				const detail = response.detail || 'Unknown error';
				voiceValidationError = detail;
				componentVoiceSamples = {
					...componentVoiceSamples,
					[component]: {
						text: '',
						audioSrc: '',
						error: detail,
						profileKey: JSON.stringify(profile)
					}
				};
				sadToast(`Voice validation failed:\n${detail}`);
				return;
			}

			const audioSrc = URL.createObjectURL(response.audio_blob);
			const previousComponentAudio = componentVoiceSamples[component].audioSrc;
			if (previousComponentAudio && previousComponentAudio !== audioSrc) {
				revokeVoiceSampleAudioSrc(previousComponentAudio);
			}
			componentVoiceSamples = {
				...componentVoiceSamples,
				[component]: {
					text: response.sample_text,
					audioSrc,
					error: '',
					profileKey: JSON.stringify(profile)
				}
			};
			voiceSampleText = response.sample_text;
			voiceSampleAudioSrc = audioSrc;
			setVoiceSampleCacheEntry(
				voiceSampleCacheKey(trimmedVoiceId, profile),
				voiceSampleText,
				voiceSampleAudioSrc
			);
			lastValidatedVoiceId = trimmedVoiceId;
			happyToast('Voice validated');
		} catch (error) {
			const detail = error instanceof Error ? error.message : 'Unknown error';
			voiceValidationError = detail;
			componentVoiceSamples = {
				...componentVoiceSamples,
				[component]: {
					text: '',
					audioSrc: '',
					error: detail,
					profileKey: JSON.stringify(profileForComponent(component))
				}
			};
			sadToast(`Voice validation failed:\n${detail}`);
		} finally {
			validatingVoiceId = false;
			validatingVoiceComponent = null;
		}
	};

	let showAssistantInstructionsPreview = false;
	let instructionsPreview = '';
	/**
	 * Preview the assistant instructions.
	 */
	const previewInstructions = async () => {
		instructionsPreview = '';

		const result = await api.previewAssistantInstructions(fetch, data.class.id, {
			instructions,
			use_latex: isLectureMode ? true : interactionMode === 'chat' && useLatex,
			use_mermaid: isLectureMode ? true : interactionMode === 'chat' && useMermaid,
			use_svg: isLectureMode ? true : interactionMode === 'chat' && useSvg,
			disable_prompt_randomization: disablePromptRandomization,
			interaction_mode: interactionMode
		});
		const expanded = api.expandResponse(result);

		if (expanded.error) {
			sadToast(
				`Could not generate the assistant instructions:\n${expanded.error.detail || 'Unknown error'}`
			);
			return;
		} else {
			instructionsPreview = expanded.data.instructions_preview;
			showAssistantInstructionsPreview = true;
			return;
		}
	};

	/**
	 * Delete the assistant.
	 */
	const deleteAssistant = async (evt: CustomEvent) => {
		evt.preventDefault();
		const private_files = [...allFSPrivateFiles, ...allCIPrivateFiles].map((f) => f.id);

		// Show loading message if there are more than 10 files attached
		if ($selectedFileSearchFiles.length + private_files.length >= 10 || private_files.length >= 5) {
			$loadingMessage = 'Deleting assistant. This may take a while.';
		}
		$loading = true;

		if (!data.assistantId) {
			await deletePrivateFiles($trashPrivateFileIds);
			$loadingMessage = '';
			$loading = false;
			sadToast(`Error: Assistant ID not found.`);
			return;
		}

		const result = await api.deleteAssistant(fetch, data.class.id, data.assistantId);
		if (result.$status >= 300) {
			await deletePrivateFiles($trashPrivateFileIds);
			$loadingMessage = '';
			$loading = false;
			sadToast(`Error deleting assistant: ${JSON.stringify(result.detail, null, '  ')}`);
			return;
		}

		await deletePrivateFiles(private_files);
		$loadingMessage = '';
		$loading = false;
		checkForChanges = false;
		happyToast('Assistant deleted');
		await invalidate(`/group/${$page.params.classId}`);
		await goto(resolve(`group/${data.class.id}/assistant`));
		return;
	};

	/**
	 * Create/save an assistant when form is submitted.
	 */
	const submitForm = async (evt: SubmitEvent) => {
		evt.preventDefault();
		if (selectedModelUnavailable) {
			sadToast(
				'The selected model is not available. Select an available model before saving the assistant.'
			);
			return;
		}
		$loadingMessage = 'Saving assistant...';
		$loading = true;

		const form = evt.target as HTMLFormElement;
		const params = parseFormData(form);

		if (preventEdits && data.assistantId) {
			const result = await api.updateAssistant(fetch, data.class.id, data.assistantId, {
				published: params.published,
				use_image_descriptions: params.use_image_descriptions
			});
			const expanded = api.expandResponse(result);

			if (expanded.error) {
				$loading = false;
				$loadingMessage = '';
				sadToast(`Could not update the assistant:\n${expanded.error.detail || 'Unknown error'}`);
				return;
			} else {
				$loading = false;
				$loadingMessage = '';
				happyToast('Assistant saved.');
				checkForChanges = false;
				await goto(resolve(`group/${data.class.id}/assistant`), { refreshAll: true });
				return;
			}
		}

		if (params.interaction_mode === 'lecture_video') {
			if (uploadingLectureVideo) {
				sadToast('Please wait for the lecture video upload to finish before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const selectedLectureVideoId = selectedLectureVideo?.id ?? null;
			if (!selectedLectureVideoId) {
				sadToast('Please upload a lecture video before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			if (!canGenerateLectureVideoManifest && !overwriteManifest) {
				sadToast('Please provide a lecture video manifest before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const parsedManifest = overwriteManifest
				? parseLectureVideoManifest(lectureVideoManifestJson)
				: { manifest: null, error: null };
			if (overwriteManifest && (!parsedManifest.manifest || parsedManifest.error)) {
				sadToast(parsedManifest.error || 'Lecture video manifest is invalid.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const trimmedVoiceId = voiceId.trim();
			if (!trimmedVoiceId) {
				sadToast('Please provide a voice ID before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			if (trimmedVoiceId !== currentVoiceId.trim() && trimmedVoiceId !== lastValidatedVoiceId) {
				sadToast('Please validate the changed voice ID before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const overwriteManifestChanged = overwriteManifest !== originalOverwriteManifest;
			const lectureVideoFieldsChanged =
				lectureVideoManifestChanged ||
				lectureVideoIdChanged ||
				lectureVideoVoiceChanged ||
				knowledgeCheckProfileChanged ||
				generationPromptChanged ||
				videoDescriptionDurationChanged ||
				overwriteManifestChanged ||
				(canRegenerateLectureVideo && regenerateRequested) ||
				(canRegenerateLectureVideo && regenerateAudioRequested) ||
				lastManifestRunFailed;

			if (data.isCreating || lectureVideoFieldsChanged) {
				params.lecture_video_id = selectedLectureVideoId;
				params.lecture_video_manifest = parsedManifest.manifest ?? undefined;
				params.voice_id = trimmedVoiceId;
				params.generation_prompt = canGenerateLectureVideoManifest
					? generationPromptForSave
					: undefined;
				params.video_description_duration_ms = canGenerateLectureVideoManifest
					? videoDescriptionDurationMs
					: undefined;
				if (canRegenerateLectureVideo) {
					params.regenerate_requested = regenerateRequested;
					params.regenerate_audio_requested = regenerateAudioRequested;
				}
				params.overwrite_manifest = overwriteManifest;
			} else {
				delete params.lecture_video_id;
				delete params.lecture_video_manifest;
				delete params.voice_id;
				delete params.generation_prompt;
				delete params.video_description_duration_ms;
				delete params.regenerate_requested;
				delete params.regenerate_audio_requested;
				delete params.overwrite_manifest;
			}
		}

		if (params.interaction_mode === 'lecture_slides') {
			if (uploadingLectureSlides) {
				sadToast('Please wait for the lecture slide upload to finish before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			if (uploadingLectureSlideMedia) {
				sadToast('Please wait for lecture slide media uploads to finish before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			if (uploadingLectureSlideContext) {
				sadToast('Please wait for lecture slide context uploads to finish before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const selectedLectureSlideDeckId = selectedLectureSlideDeck?.id ?? null;
			if (!selectedLectureSlideDeckId) {
				sadToast('Please upload lecture slides before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const trimmedVoiceId = voiceId.trim();
			if (!trimmedVoiceId) {
				sadToast('Please provide a voice ID before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			if (trimmedVoiceId !== currentVoiceId.trim() && trimmedVoiceId !== lastValidatedVoiceId) {
				sadToast('Please validate the changed voice ID before saving.');
				$loading = false;
				$loadingMessage = '';
				return;
			}
			let lectureSlideJsonAppliedChanges = false;
			if (lectureSlideContentJsonDirty) {
				const parsedContent = parseLectureSlideContentJson(lectureSlideContentJson);
				if (!parsedContent.content || parsedContent.error) {
					sadToast(parsedContent.error || 'Lecture slide content JSON is invalid.');
					$loading = false;
					$loadingMessage = '';
					return;
				}
				lectureSlideJsonAppliedChanges =
					JSON.stringify(parsedContent.content) !==
					JSON.stringify(lectureSlideContentJsonDocument());
				if (lectureSlideJsonAppliedChanges) {
					applyLectureSlideContentJson(parsedContent.content);
				}
				lectureSlideContentJsonDirty = false;
				lectureSlideContentJson = stringifyLectureSlideContentJson();
			}
			for (const page of lectureSlidePageDrafts) {
				if (page.content_kind === 'video' && !page.video_muted) continue;
				const pronunciationError = lecturePronunciationError(page.narration_text || '');
				if (pronunciationError) {
					sadToast(`Slide ${page.position + 1} narration: ${pronunciationError}`);
					$loading = false;
					$loadingMessage = '';
					return;
				}
			}
			const lectureSlideQuestionError = validateLectureSlideQuestionDrafts(
				lectureSlideQuestionDrafts
			);
			if (lectureSlideQuestionError) {
				sadToast(lectureSlideQuestionError);
				$loading = false;
				$loadingMessage = '';
				return;
			}

			const lectureSlideFieldsChanged =
				lectureSlideDeckIdChanged ||
				lectureSlidePagesChanged ||
				lectureSlideQuestionsChanged ||
				lectureSlideJsonAppliedChanges ||
				lectureSlideAdditionalContextFilesChanged ||
				lectureSlideVoiceChanged ||
				narrationProfileChanged ||
				knowledgeCheckProfileChanged ||
				slideGenerationPromptChanged ||
				slideNarrationPromptChanged ||
				regenerateSlideNarrationRequested ||
				regenerateSlideQuestionsRequested ||
				regenerateSlideAudioRequested;
			const shouldSubmitLectureSlideQuestions =
				data.isCreating ||
				lectureSlideDeckIdChanged ||
				lectureSlideQuestionsChanged ||
				lectureSlideJsonAppliedChanges;

			if (data.isCreating || lectureSlideFieldsChanged) {
				params.lecture_slide_deck_id = selectedLectureSlideDeckId;
				params.lecture_slide_page_notes = lectureSlidePageDrafts.map(lectureSlideDraftToPageNotes);
				if (
					data.isCreating ||
					lectureSlideDeckIdChanged ||
					lectureSlidePagesChanged ||
					lectureSlideJsonAppliedChanges
				) {
					params.lecture_slide_content_items = lectureSlidePageDrafts.map(
						lectureSlideDraftToContentItem
					);
				} else {
					delete params.lecture_slide_content_items;
				}
				params.lecture_slide_additional_context_file_ids = lectureSlideAdditionalContextFiles.map(
					(file) => file.id
				);
				params.lecture_slide_additional_context_file_metadata =
					lectureSlideAdditionalContextFiles.map(lectureSlideContextFileMetadataSignature);
				if (shouldSubmitLectureSlideQuestions) {
					params.lecture_slide_questions = lectureSlideQuestionDrafts.map(
						lectureSlideQuestionDraftToInput
					);
				} else {
					delete params.lecture_slide_questions;
				}
				params.voice_id = trimmedVoiceId;
				params.generation_prompt = slideGenerationPrompt;
				params.narration_prompt = slideNarrationPrompt;
				params.regenerate_narration_requested = regenerateSlideNarrationRequested;
				params.regenerate_questions_requested = regenerateSlideQuestionsRequested;
				params.regenerate_audio_requested = regenerateSlideAudioRequested;
			} else {
				delete params.lecture_slide_deck_id;
				delete params.lecture_slide_page_notes;
				delete params.lecture_slide_content_items;
				delete params.lecture_slide_additional_context_file_ids;
				delete params.lecture_slide_additional_context_file_metadata;
				delete params.lecture_slide_questions;
				delete params.voice_id;
				delete params.generation_prompt;
				delete params.narration_prompt;
				delete params.regenerate_narration_requested;
				delete params.regenerate_questions_requested;
				delete params.regenerate_audio_requested;
			}
		}

		if (params.file_search_file_ids.length > fileSearchMetadata.max_count) {
			sadToast(`You can only select up to ${fileSearchMetadata.max_count} files for File Search.`);
			$loading = false;
			$loadingMessage = '';
			return;
		}

		if (params.code_interpreter_file_ids.length > codeInterpreterMetadata.max_count) {
			sadToast(
				`You can only select up to ${codeInterpreterMetadata.max_count} files for Code Interpreter.`
			);
			$loading = false;
			$loadingMessage = '';
			return;
		}

		const result = !data.assistantId
			? await api.createAssistant(fetch, data.class.id, params)
			: await api.updateAssistant(fetch, data.class.id, data.assistantId, params);
		const expanded = api.expandResponse(result);

		if (expanded.error) {
			$loading = false;
			$loadingMessage = '';
			sadToast(`Could not save your response:\n${expanded.error.detail || 'Unknown error'}`);
		} else {
			const savedAssistantId = expanded.data.id;
			let avatarError = '';
			if (avatarFile) {
				try {
					await api.uploadAssistantAvatar(data.class.id, savedAssistantId, avatarFile).promise;
				} catch (error) {
					avatarError = api.isFileUploadFailure(error)
						? error.error.detail
						: error instanceof Error
							? error.message
							: 'Unknown error';
				}
			} else if (removeAvatar) {
				try {
					const avatarResult = await api.deleteAssistantAvatar(
						fetch,
						data.class.id,
						savedAssistantId
					);
					const expandedAvatarResult = api.expandResponse(avatarResult);
					if (expandedAvatarResult.error) {
						avatarError = expandedAvatarResult.error.detail || 'Unknown error';
					}
				} catch (error) {
					avatarError = error instanceof Error ? error.message : 'Unknown error';
				}
			}
			if (params.interaction_mode !== 'lecture_video' && lectureVideoDraftIds.size > 0) {
				await cleanupLectureVideoDrafts();
				selectedLectureVideo = data.isCreating ? null : currentLectureVideo;
			}
			$loading = false;
			$loadingMessage = '';
			if (avatarError) {
				sadToast(`Assistant saved, but the avatar could not be updated:\n${avatarError}`);
			} else {
				happyToast('Assistant saved');
			}
			checkForChanges = false;
			await invalidate(`/group/${$page.params.classId}`);
			await goto(resolve(`group/${data.class.id}/assistant`));
		}
	};

	const switchAssistantVersion = () => {
		if (!canSwitchAssistantVersion || preventEdits || assistantVersion === null) {
			return;
		}
		const switchingToNextGen = assistantVersion !== 3;
		if (
			!confirm(
				switchingToNextGen
					? 'Convert this assistant to Next-Gen when you save?\n\nDo not use for important assistants where transcription accuracy is critical.'
					: 'Switch this assistant back to Classic when you save?'
			)
		) {
			return;
		}
		alert(
			switchingToNextGen
				? 'After saving, this assistant will be converted to Next-Gen. You can always switch back to Classic later if needed.'
				: 'After saving, this assistant will be switched back to Classic.'
		);
		convertToNextGen = switchingToNextGen;
		forcedAssistantVersion = switchingToNextGen ? 3 : 2;
	};

	// Handle file upload
	const handleUpload = (f: File, onProgress: (p: number) => void) => {
		return api.uploadUserFile(data.class.id, data.me.user!.id, f, { onProgress });
	};

	beforeNavigate(async (nav) => {
		if (nav.shallow && nav.type === 'goto') return;

		if (!assistantForm || !nav.to) {
			return;
		}

		// Confirm before leaving the page, unless we've decided otherwise (e.g. after saving).
		if (checkForChanges) {
			const params = parseFormData(assistantForm);
			const dirtyFields = findAllDirtyFields(params);
			if (dirtyFields.length > 0) {
				if (
					!confirm(
						`Your changes to the following fields have not been saved:\n\n  ${dirtyFields.join(
							', '
						)}\n\nAre you sure you want to leave this page?`
					)
				) {
					nav.cancel();
					return;
				}
			}

			// Delete any private files that were uploaded but not saved.
			const filesToDelete = [...$privateUploadFSFileInfo, ...$privateUploadCIFileInfo]
				.filter((f) => f.state === 'success')
				.map((f) => f.response as ServerFile);
			const fileIdsToDelete = [
				...$trashPrivateFileIds,
				...filesToDelete.map((file) => file.id),
				...lectureSlideAdditionalContextUploadedFiles.map((file) => file.file_object_id)
			];

			if (fileIdsToDelete.length) {
				$loadingMessage = 'Cleaning up files you uploaded...';
				$loading = true;
				await deletePrivateFiles([...new Set(fileIdsToDelete)]);
				$loading = false;
				$loadingMessage = '';
			}
			if (lectureVideoDraftIds.size > 0) {
				$loadingMessage = 'Cleaning up lecture video drafts...';
				$loading = true;
				await cleanupLectureVideoDrafts();
				$loading = false;
				$loadingMessage = '';
			}
			if (lectureSlideMediaUploadTasks.size > 0) {
				$loadingMessage = 'Waiting for lecture slide media uploads...';
				$loading = true;
				await waitForLectureSlideMediaUploads();
			}
			if (lectureSlideUploadedMediaIds.size > 0) {
				$loadingMessage = 'Cleaning up lecture slide media...';
				$loading = true;
				const cleanupSucceeded = await cleanupLectureSlideMediaUploads();
				$loading = false;
				$loadingMessage = '';
				if (!cleanupSucceeded) {
					nav.cancel();
					return;
				}
			}

			// Now manually navigate to the intended destination
			checkForChanges = false;
			return;
		}
	});
</script>

<div class="w-full p-12 pt-6">
	<div class="flex flex-row justify-between">
		<Heading tag="h2" class="mb-6 font-serif text-3xl font-medium text-blue-dark-40">
			{#if data.isCreating}
				New assistant
			{:else if preventEdits}
				View assistant
			{:else}
				Edit assistant
			{/if}
		</Heading>
		{#if !data.isCreating && !preventEdits}
			<div class="flex shrink-0 items-start">
				<Button
					pill
					size="sm"
					class="border border-red-700 bg-white text-red-700 hover:bg-red-700 hover:text-white"
					type="button"
					onclick={() => (deleteModal = true)}
					disabled={$loading || uploadingFSPrivate || uploadingCIPrivate}>Delete assistant</Button
				>

				<Modal bind:open={deleteModal} size="xs" autoclose>
					<ConfirmationModal
						warningTitle={`Delete ${data?.assistant?.name || 'this assistant'}?`}
						warningDescription="All threads associated with this assistant will become read-only."
						warningMessage="This action cannot be undone."
						cancelButtonText="Cancel"
						confirmText="delete"
						confirmButtonText="Delete assistant"
						on:cancel={() => (deleteModal = false)}
						on:confirm={deleteAssistant}
					/>
				</Modal>
			</div>
		{/if}
	</div>
	{#if assistantStatusUpdates.length > 0}
		<fieldset class="-mt-2 mb-6 min-w-0 rounded-2xl border border-gray-200 bg-white px-4 py-3">
			<legend
				class="ml-2.5 px-2 text-[11px] font-semibold tracking-[0.18em] text-gray-600 uppercase"
				>Issues affecting this assistant</legend
			>
			<div class="-mx-3">
				<StatusErrors {assistantStatusUpdates} />
			</div>
		</fieldset>
	{/if}
	{#if preventEdits}
		<div
			class="border-gradient-to-r col-span-2 mb-4 flex items-center rounded-lg bg-gradient-to-r from-gray-800 to-gray-600 p-4 text-white"
		>
			{#if groupArchived}
				<ArchiveOutline class="mr-3 h-8 w-8" />
				<span> This group is archived and read-only. Assistant edits are unavailable. </span>
			{:else}
				<LockSolid class="mr-3 h-8 w-8" />
				<span>
					This assistant is locked and cannot be edited. To make changes, create a new assistant.
					You can still publish or unpublish this assistant if you have the necessary permissions.
					For more information, contact your Group's administrator.
				</span>
			{/if}
		</div>
	{/if}
	{#if lectureVideoConfigLoadError}
		<div class="col-span-2 mb-4 rounded-lg border border-red-300 bg-red-50 p-4 text-red-900">
			<div class="flex items-start gap-3">
				<ExclamationCircleOutline class="mt-0.5 h-6 w-6 shrink-0 text-red-600" />
				<div>
					<div class="text-sm font-semibold">Lecture video configuration could not be loaded</div>
					<div class="mt-1 text-sm">
						PingPong could not load this assistant&apos;s current lecture video settings. To repair
						this assistant, upload a replacement lecture video, enter a valid manifest and voice ID,
						then save.
					</div>
					<div class="mt-2 text-sm">{lectureVideoConfigLoadErrorMessage}</div>
					{#if lectureVideoConfigLoadError.$status}
						<div class="mt-1 text-xs text-red-700">
							HTTP {lectureVideoConfigLoadError.$status}
						</div>
					{/if}
				</div>
			</div>
		</div>
	{/if}
	{#if lectureSlideConfigLoadError}
		<div class="col-span-2 mb-4 rounded-lg border border-red-300 bg-red-50 p-4 text-red-900">
			<div class="flex items-start gap-3">
				<ExclamationCircleOutline class="mt-0.5 h-6 w-6 shrink-0 text-red-600" />
				<div>
					<div class="text-sm font-semibold">Lecture slide configuration could not be loaded</div>
					<div class="mt-1 text-sm">
						PingPong could not load this assistant&apos;s current lecture slide settings. To repair
						this assistant, upload a replacement PDF, enter a valid voice ID, then save.
					</div>
					<div class="mt-2 text-sm">{lectureSlideConfigLoadErrorMessage}</div>
					{#if lectureSlideConfigLoadError.$status}
						<div class="mt-1 text-xs text-red-700">
							HTTP {lectureSlideConfigLoadError.$status}
						</div>
					{/if}
				</div>
			</div>
		</div>
	{/if}
	<Modal
		title="Assistant Prompt Preview"
		size="lg"
		bind:open={showAssistantInstructionsPreview}
		autoclose
		outsideclose
	>
		<pre class="m-0 text-sm whitespace-pre-wrap text-gray-700">{decodeHtmlEntities(
				instructionsPreview
			)}</pre>
	</Modal>

	<input
		bind:this={lectureSlideMediaInput}
		type="file"
		multiple
		accept="application/pdf,image/png,image/jpeg,image/webp,image/gif,video/mp4,video/webm"
		class="hidden"
		onchange={handleLectureSlideMediaFileChange}
	/>
	{#if showMCPServerModal}
		<MCPServerModal
			mcpServerRecordFromServer={mcpServerEditFromServer}
			mcpServerLocalDraft={mcpServerEdit}
			{mcpServerEditIndex}
			on:save={(e) => saveMCPServerAndCloseModal(e.detail.mcpServer, e.detail.index)}
			on:close={() => resetDraftMCPServerAndCloseModal()}
		/>
	{/if}

	<Modal
		size="xl"
		bind:open={lectureSlideEditorOpen}
		onclose={() => (lectureSlideEditorOpen = false)}
	>
		<slot name="header">
			<div class="space-y-1">
				<Heading tag="h3" class="font-serif text-2xl font-medium text-blue-dark-40">
					Edit Lecture Slides
				</Heading>
				<p class="text-sm text-gray-500">
					Review each slide, fine-tune narration, and add knowledge checks between slides.
				</p>
			</div>
		</slot>
		<div
			class="flex max-h-[80vh] min-h-[560px] flex-col overflow-hidden lg:grid lg:grid-cols-[minmax(0,1.2fr)_minmax(360px,0.8fr)] lg:grid-rows-[minmax(0,1fr)_auto] lg:border-y lg:border-gray-200"
		>
			<div class="grid min-h-0 flex-1 border-y border-gray-200 lg:contents">
				<div class="flex min-h-[420px] overflow-hidden bg-gray-50 lg:border-r lg:border-gray-200">
					{#if selectedLectureSlidePage?.content_kind === 'slide' && lectureSlideSourceUrl}
						<div class="relative flex h-full w-full">
							<PdfPageViewer
								sourceUrl={lectureSlideSourceUrl}
								pageNumber={(selectedLectureSlidePage.source_page_number ?? 0) + 1}
								slideLabel={selectedLectureSlideLabel}
								previousDisabled={selectedLectureSlideIndex <= 0}
								nextDisabled={selectedLectureSlideIndex < 0 ||
									selectedLectureSlideIndex >= lectureSlidePages.length - 1}
								onPrevious={() => goToAdjacentLectureSlide(-1)}
								onNext={() => goToAdjacentLectureSlide(1)}
							/>
							{#if !preventEdits && lectureSlidePages.length > 1}
								<Button
									type="button"
									color="red"
									size="xs"
									class="absolute top-3 right-3"
									onclick={() => removeLectureSlideMedia(selectedLectureSlidePage?.position ?? 0)}
								>
									Remove slide
								</Button>
							{/if}
						</div>
					{:else if selectedLectureSlidePage?.media_url}
						<div class="relative flex h-full w-full items-center justify-center bg-black">
							{#if selectedLectureSlidePage.content_kind === 'video'}
								<video
									src={selectedLectureSlidePage.media_url}
									muted={selectedLectureSlidePage.video_muted ?? false}
									controls
									class="h-full w-full object-contain"
								></video>
							{:else}
								<img
									src={selectedLectureSlidePage.media_url}
									alt={selectedLectureSlidePage.media_filename || 'Inserted media'}
									class="h-full w-full object-contain"
								/>
							{/if}
							{#if !preventEdits}
								<Button
									type="button"
									color="red"
									size="xs"
									class="absolute top-3 right-3"
									onclick={() => removeLectureSlideMedia(selectedLectureSlidePage?.position ?? 0)}
								>
									Remove media
								</Button>
							{/if}
						</div>
					{:else}
						<div
							class="flex h-full min-h-[420px] w-full items-center justify-center text-sm text-gray-500"
						>
							No slide source is available.
						</div>
					{/if}
				</div>
				<div
					class="flex min-h-0 flex-col overflow-hidden bg-white lg:col-start-2 lg:row-span-2 lg:row-start-1"
				>
					<div class="flex items-center justify-between gap-3 border-b border-gray-200 px-5 py-4">
						<div class="flex min-w-0 items-center gap-2.5">
							<span
								class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg {selectedLectureSlideQuestion
									? 'bg-gray-900 text-white'
									: 'bg-gray-100 text-gray-600'}"
							>
								{#if selectedLectureSlideQuestion}
									<QuestionCircleOutline class="h-5 w-5" />
								{:else}
									<FilePdfOutline class="h-5 w-5" />
								{/if}
							</span>
							<div class="min-w-0">
								<div class="truncate text-sm font-semibold text-gray-900">
									{#if selectedLectureSlideQuestion}
										Q{selectedLectureSlideQuestionNumber}: after slide {selectedLectureSlideQuestion.slide_position +
											1}
									{:else}
										{selectedLectureSlideLabel}
									{/if}
								</div>
								<div class="truncate text-xs text-gray-500">
									{selectedLectureSlideDeck?.filename || 'Lecture slides'}
								</div>
							</div>
						</div>
						{#if selectedLectureSlidePage && !selectedLectureSlideQuestion}
							<button
								type="button"
								disabled={preventEdits}
								onclick={() => addLectureSlideQuestion(selectedLectureSlidePage?.position ?? 0)}
								class="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-semibold text-white shadow-sm transition-colors hover:bg-gray-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-900/20 disabled:cursor-not-allowed disabled:opacity-50"
							>
								<PlusOutline class="h-3.5 w-3.5" />
								Add question
							</button>
						{/if}
					</div>
					{#if selectedLectureSlideQuestion}
						<div class="min-h-0 flex-1 overflow-y-auto">
							<div class="space-y-5 px-5 py-5">
								<div class="space-y-2.5">
									<div class="text-[11px] font-semibold tracking-wide text-gray-500 uppercase">
										How should this question be handled?
									</div>
									<div class="grid gap-2 sm:grid-cols-3">
										{#each Object.entries(lectureSlideQuestionModeDetails) as [mode, details] (mode)}
											{@const Icon = details.icon}
											{@const isActive = selectedLectureSlideQuestion.mode === mode}
											<button
												type="button"
												disabled={preventEdits}
												aria-pressed={isActive}
												class="group relative flex flex-col gap-2 rounded-xl border p-3 text-left transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-900/15 disabled:cursor-not-allowed disabled:opacity-60 {isActive
													? 'border-gray-900 bg-gray-50 shadow-sm'
													: 'border-gray-200 bg-white hover:border-gray-400 hover:shadow-sm'}"
												onclick={() =>
													setLectureSlideQuestionMode(
														selectedLectureSlideQuestion.client_id,
														mode as api.LectureSlideQuestionDraftMode
													)}
											>
												<span
													class="flex h-8 w-8 items-center justify-center rounded-lg transition-colors {isActive
														? 'bg-gray-900 text-white'
														: 'bg-gray-100 text-gray-500 group-hover:bg-gray-200'}"
												>
													<Icon class="h-4 w-4" />
												</span>
												<span class="block">
													<span class="block text-sm font-semibold text-gray-900"
														>{details.label}</span
													>
													<span class="mt-0.5 block text-[11px] font-medium text-gray-400"
														>{details.tagline}</span
													>
												</span>
												{#if isActive}
													<span
														class="absolute top-2 right-2 flex h-4 w-4 items-center justify-center rounded-full bg-gray-900 text-white"
													>
														<CheckOutline class="h-2.5 w-2.5" />
													</span>
												{/if}
											</button>
										{/each}
									</div>
									{#if selectedLectureSlideQuestionModeDetails}
										{@const ResultIcon = selectedLectureSlideQuestionModeDetails.icon}
										<div
											class="flex items-start gap-2 rounded-xl border border-gray-200 bg-gray-50 p-3 text-sm text-gray-600"
										>
											<ResultIcon class="mt-0.5 h-4 w-4 shrink-0 text-gray-400" />
											<span>{selectedLectureSlideQuestionModeDetails.result}</span>
										</div>
									{/if}
								</div>

								{#if selectedLectureSlideQuestion.mode === 'complete'}
									<div class="space-y-2.5">
										<div class="text-[11px] font-semibold tracking-wide text-gray-500 uppercase">
											Question type
										</div>
										<div class="grid gap-2 sm:grid-cols-2">
											{#each lectureSlideQuestionTypeDetails as details (details.type)}
												{@const Icon = details.icon}
												{@const isActive =
													(selectedLectureSlideQuestion.type || 'single_select') === details.type}
												<button
													type="button"
													disabled={preventEdits}
													aria-pressed={isActive}
													class="group relative flex items-center gap-2.5 rounded-xl border p-3 text-left transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-900/15 disabled:cursor-not-allowed disabled:opacity-60 {isActive
														? 'border-gray-900 bg-gray-50 shadow-sm'
														: 'border-gray-200 bg-white hover:border-gray-400 hover:shadow-sm'}"
													onclick={() =>
														(lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map(
															(question) =>
																question.client_id === selectedLectureSlideQuestion.client_id
																	? { ...question, type: details.type }
																	: question
														))}
												>
													<span
														class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg transition-colors {isActive
															? 'bg-gray-900 text-white'
															: 'bg-gray-100 text-gray-500 group-hover:bg-gray-200'}"
													>
														<Icon class="h-4 w-4" />
													</span>
													<span class="block">
														<span class="block text-sm font-semibold text-gray-900"
															>{details.label}</span
														>
														<span class="mt-0.5 block text-[11px] font-medium text-gray-400"
															>{details.tagline}</span
														>
													</span>
													{#if isActive}
														<span
															class="absolute top-2 right-2 flex h-4 w-4 items-center justify-center rounded-full bg-gray-900 text-white"
														>
															<CheckOutline class="h-2.5 w-2.5" />
														</span>
													{/if}
												</button>
											{/each}
										</div>
									</div>
								{/if}
								{#if selectedLectureSlideQuestion.mode === 'marker'}
									<div class="rounded-lg border border-dashed border-gray-300 bg-white p-4">
										<div class="text-sm font-semibold text-gray-900">
											Question marker after slide {selectedLectureSlideQuestion.slide_position + 1}
										</div>
										<p class="mt-1 text-sm text-gray-500">
											No prompt, narration, answers, or correct answer are needed. On save, the
											model will generate one complete question for this slide break.
										</p>
									</div>
								{:else}
									<div class="space-y-1.5">
										<Label
											for="slide_question_text"
											class="text-xs font-semibold text-gray-500 uppercase"
										>
											Question prompt{selectedLectureSlideQuestion.mode === 'partial'
												? ' hint'
												: ''}
										</Label>
										<Textarea
											id="slide_question_text"
											rows={2}
											placeholder={selectedLectureSlideQuestion.mode === 'partial'
												? 'Optional: start the question and let the model finish it.'
												: 'What do you want to ask after this slide?'}
											class="resize-none rounded-lg border-gray-300 text-base font-medium text-gray-900 focus:border-gray-900 focus:ring-gray-900"
											value={selectedLectureSlideQuestion.question_text}
											disabled={preventEdits}
											oninput={(event) =>
												updateLectureSlideQuestionDraft(
													selectedLectureSlideQuestion.client_id,
													'question_text',
													(event.target as HTMLTextAreaElement).value
												)}
										/>
									</div>

									<div class="space-y-1.5">
										<Label
											for="slide_question_intro_text"
											class="text-xs font-semibold text-gray-500 uppercase"
										>
											Spoken intro{selectedLectureSlideQuestion.mode === 'partial' ? ' hint' : ''}
										</Label>
										<Textarea
											id="slide_question_intro_text"
											rows={3}
											placeholder={selectedLectureSlideQuestion.mode === 'partial'
												? 'Optional: give the model a narration cue to preserve.'
												: 'Optional narration spoken right before the question.'}
											class="resize-none rounded-lg border-gray-300 text-sm focus:border-gray-900 focus:ring-gray-900"
											value={selectedLectureSlideQuestion.intro_text}
											disabled={preventEdits}
											oninput={(event) =>
												updateLectureSlideQuestionDraft(
													selectedLectureSlideQuestion.client_id,
													'intro_text',
													(event.target as HTMLTextAreaElement).value
												)}
										/>
										<Helper class="text-xs text-gray-400">
											Saving narration changes regenerates this question's audio. Use
											<span class="font-mono">{LECTURE_PRONUNCIATION_EXAMPLE}</span> for a pronunciation
											override.
										</Helper>
									</div>

									{#if selectedLectureSlideQuestion.mode === 'complete' && selectedLectureSlideQuestion.type === 'open_ended'}
										<div class="space-y-1.5">
											<Label
												for="slide_question_passing_criteria"
												class="text-xs font-semibold text-gray-500 uppercase"
											>
												What should a correct answer include?
											</Label>
											<Textarea
												id="slide_question_passing_criteria"
												rows={3}
												placeholder="e.g. Evaporation removes heat from the skin, which cools the body."
												class="resize-none rounded-lg border-gray-300 text-sm focus:border-gray-900 focus:ring-gray-900"
												value={selectedLectureSlideQuestion.passing_criteria || ''}
												disabled={preventEdits}
												oninput={(event) =>
													updateLectureSlideQuestionDraft(
														selectedLectureSlideQuestion.client_id,
														'passing_criteria',
														(event.target as HTMLTextAreaElement).value
													)}
											/>
											<Helper class="text-xs text-gray-400">
												Describe the answer or concepts the student must demonstrate. Equivalent
												wording is accepted. Students never see this.
											</Helper>
										</div>
										<div class="rounded-xl border border-gray-200 bg-gray-50 p-3">
											<Checkbox
												id="slide_question_allow_skip"
												class="text-sm font-medium text-gray-900"
												disabled={preventEdits}
												checked={selectedLectureSlideQuestion.allow_skip || false}
												onchange={(event) => {
													const allow_skip = (event.target as HTMLInputElement).checked;
													lectureSlideQuestionDrafts = lectureSlideQuestionDrafts.map((question) =>
														question.client_id === selectedLectureSlideQuestion.client_id
															? { ...question, allow_skip }
															: question
													);
												}}>Allow students to skip this check</Checkbox
											>
											<Helper class="mt-1 ml-6 text-xs text-gray-400">
												Students can move on without passing. Skips are recorded separately from
												passes.
											</Helper>
										</div>
									{:else}
										<div class="space-y-2.5">
											<div class="flex items-end justify-between">
												<div>
													<div class="text-xs font-semibold text-gray-500 uppercase">
														Answers{selectedLectureSlideQuestion.mode === 'partial'
															? ' / hints'
															: ''}
													</div>
													<div class="text-xs text-gray-400">
														{selectedLectureSlideQuestion.mode === 'partial'
															? 'Optional: add answer hints or mark a correct-answer hint.'
															: selectedLectureSlideQuestion.options.length === 1
																? 'Single-answer questions are not graded.'
																: 'Tap the circle to mark the correct one.'}
													</div>
													<div class="text-xs text-gray-400">
														Spoken feedback supports
														<span class="font-mono">{LECTURE_PRONUNCIATION_EXAMPLE}</span>.
													</div>
												</div>
												<Button
													type="button"
													color="light"
													size="xs"
													class="gap-1 rounded-lg border-gray-300"
													disabled={preventEdits}
													onclick={() =>
														addLectureSlideQuestionOption(selectedLectureSlideQuestion.client_id)}
												>
													<PlusOutline class="h-3.5 w-3.5" />
													Add
												</Button>
											</div>
											{#if selectedLectureSlideQuestion.mode === 'complete' && selectedLectureSlideQuestion.options.length > 1}
												<Checkbox
													checked={!selectedLectureSlideQuestion.options.some(
														(option) => option.correct
													)}
													disabled={preventEdits}
													onchange={(event) =>
														setLectureSlideQuestionCorrectOption(
															selectedLectureSlideQuestion.client_id,
															(event.target as HTMLInputElement).checked
																? null
																: (selectedLectureSlideQuestion.options[0]?.client_id ?? null)
														)}>No correct answer</Checkbox
												>
											{/if}
											{#if selectedLectureSlideQuestion.options.length > 0}
												<div class="space-y-2.5">
													{#each selectedLectureSlideQuestion.options as option, optionIndex (option.client_id)}
														<div
															class="group relative rounded-lg border p-3 transition-all duration-150 {option.correct
																? 'border-gray-900 bg-gray-50'
																: 'border-gray-200 bg-white hover:border-gray-400'}"
														>
															{#if option.correct}
																<span
																	class="absolute -top-2 left-9 rounded bg-gray-900 px-2 py-0.5 text-[10px] leading-none font-semibold text-white"
																>
																	Correct
																</span>
															{/if}
															<div class="flex items-start gap-3">
																{#if selectedLectureSlideQuestion.mode === 'partial' || selectedLectureSlideQuestion.options.length > 1}
																	<button
																		type="button"
																		role="radio"
																		aria-checked={option.correct}
																		aria-label={`Mark option ${optionIndex + 1} as correct`}
																		disabled={preventEdits}
																		onclick={() =>
																			setLectureSlideQuestionCorrectOption(
																				selectedLectureSlideQuestion.client_id,
																				option.client_id
																			)}
																		class="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border-2 transition disabled:cursor-not-allowed {option.correct
																			? 'border-gray-900 bg-gray-900 text-white'
																			: 'border-gray-300 text-transparent hover:border-gray-700 hover:text-gray-700'}"
																	>
																		<CheckOutline class="h-3.5 w-3.5" />
																	</button>
																{/if}
																<div class="min-w-0 flex-1 space-y-2">
																	<input
																		id={`slide_question_option_${option.client_id}`}
																		value={option.option_text}
																		placeholder={`Answer option ${optionIndex + 1}`}
																		disabled={preventEdits}
																		class="w-full border-0 border-b border-transparent bg-transparent p-0 pb-1 text-sm font-medium text-gray-900 placeholder:font-normal placeholder:text-gray-400 focus:border-gray-700 focus:ring-0 focus:outline-none disabled:cursor-not-allowed"
																		oninput={(event) =>
																			updateLectureSlideQuestionOptionDraft(
																				selectedLectureSlideQuestion.client_id,
																				option.client_id,
																				'option_text',
																				(event.target as HTMLInputElement).value
																			)}
																	/>
																	<textarea
																		id={`slide_question_feedback_${option.client_id}`}
																		rows={2}
																		value={option.post_answer_text}
																		placeholder="Spoken feedback when this answer is chosen (optional)"
																		disabled={preventEdits}
																		class="w-full resize-none rounded-lg bg-gray-50 px-2.5 py-1.5 text-xs text-gray-600 placeholder:text-gray-400 focus:bg-white focus:ring-1 focus:ring-gray-700 focus:outline-none disabled:cursor-not-allowed"
																		oninput={(event) =>
																			updateLectureSlideQuestionOptionDraft(
																				selectedLectureSlideQuestion.client_id,
																				option.client_id,
																				'post_answer_text',
																				(event.target as HTMLTextAreaElement).value
																			)}></textarea>
																</div>
																<button
																	type="button"
																	class="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-gray-400 opacity-0 transition group-hover:opacity-100 hover:bg-gray-100 hover:text-red-600 focus:opacity-100 disabled:cursor-not-allowed disabled:opacity-0"
																	disabled={preventEdits ||
																		selectedLectureSlideQuestion.options.length <= 1}
																	aria-label={`Remove option ${optionIndex + 1}`}
																	title={`Remove option ${optionIndex + 1}`}
																	onclick={() =>
																		removeLectureSlideQuestionOption(
																			selectedLectureSlideQuestion.client_id,
																			option.client_id
																		)}
																>
																	<TrashBinOutline class="h-4 w-4" />
																</button>
															</div>
														</div>
													{/each}
												</div>
											{:else}
												<button
													type="button"
													disabled={preventEdits}
													onclick={() =>
														addLectureSlideQuestionOption(selectedLectureSlideQuestion.client_id)}
													class="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-gray-300 bg-gray-50 px-4 py-4 text-sm font-medium text-gray-700 transition hover:border-gray-500 hover:bg-white disabled:cursor-not-allowed disabled:opacity-60"
												>
													<PlusOutline class="h-4 w-4" />
													Add an answer hint
												</button>
											{/if}
										</div>
									{/if}
								{/if}
							</div>
							<div
								class="sticky bottom-0 z-10 flex items-center justify-between border-t border-gray-200 bg-white px-5 py-4"
							>
								<Button
									type="button"
									color="light"
									size="sm"
									class="gap-1.5 rounded-lg border-gray-300"
									onclick={() => selectLectureSlide(selectedLectureSlideQuestion.slide_position)}
								>
									<ArrowLeftOutline class="h-4 w-4" />
									Back to slide
								</Button>
								<Button
									type="button"
									color="red"
									size="sm"
									class="gap-1.5"
									disabled={preventEdits}
									onclick={() =>
										removeLectureSlideQuestion(selectedLectureSlideQuestion?.client_id || '')}
								>
									<TrashBinOutline class="h-4 w-4" />
									Delete question
								</Button>
							</div>
						</div>
					{:else if selectedLectureSlidePage}
						<div class="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-5">
							{#if selectedLectureSlidePage.content_kind === 'video'}
								<Checkbox
									checked={selectedLectureSlidePage.video_muted ?? false}
									disabled={preventEdits || selectedLectureSlidePage.media_has_audio === false}
									onchange={(event) =>
										setLectureSlideVideoMuted(
											selectedLectureSlidePage.position,
											(event.target as HTMLInputElement).checked
										)}
								>
									Mute original audio and generate narration
								</Checkbox>
							{/if}
							<div class="space-y-1.5">
								<Label
									for="slide_author_notes"
									class="text-xs font-semibold text-gray-500 uppercase"
								>
									Author notes
								</Label>
								<Textarea
									id="slide_author_notes"
									rows={2}
									placeholder="Instructor notes used when generating narration for this slide."
									class="field-sizing-content max-h-32 min-h-16 resize-none overflow-y-auto rounded-lg border-gray-300 text-sm focus:border-gray-900 focus:ring-gray-900"
									value={selectedLectureSlidePage.user_notes || ''}
									disabled={preventEdits}
									oninput={(event) =>
										updateLectureSlidePageDraft(
											selectedLectureSlidePage.position,
											'user_notes',
											(event.target as HTMLTextAreaElement).value
										)}
								/>
							</div>
							<div class="space-y-1.5">
								<Label
									for="slide_narration_text"
									class="text-xs font-semibold text-gray-500 uppercase"
								>
									Narration
								</Label>
								{#if selectedLectureSlidePage.content_kind === 'video' && !selectedLectureSlidePage.video_muted}
									<div
										class="rounded-lg border border-gray-200 bg-gray-50 p-3 text-sm text-gray-600"
									>
										This clip uses its original audio. PingPong transcribes it for captions, chat
										context, and knowledge checks; generated narration is not added.
									</div>
								{:else if !selectedLectureSlideHasNarration}
									<div
										class="mb-1 rounded-lg border border-gray-200 bg-gray-50 p-3 text-sm text-gray-600"
									>
										Narration will become editable after it has been generated.
									</div>
								{/if}
								{#if selectedLectureSlidePage.content_kind !== 'video' || selectedLectureSlidePage.video_muted}
									<Textarea
										id="slide_narration_text"
										rows={3}
										placeholder="The spoken narration for this slide."
										class="field-sizing-content max-h-40 min-h-20 resize-none overflow-y-auto rounded-lg border-gray-300 text-sm focus:border-gray-900 focus:ring-gray-900"
										value={selectedLectureSlidePage.narration_text || ''}
										disabled={preventEdits || !selectedLectureSlideHasNarration}
										oninput={(event) =>
											updateLectureSlidePageDraft(
												selectedLectureSlidePage.position,
												'narration_text',
												(event.target as HTMLTextAreaElement).value
											)}
									/>
									<Helper class="text-xs text-gray-400">
										Saving manual narration edits regenerates audio. Use
										<span class="font-mono">{LECTURE_PRONUNCIATION_EXAMPLE}</span> to display “lead” and
										pronounce it “leed.” Words or phrases are supported on either side of the arrow.
									</Helper>
								{/if}
							</div>
							<div class="space-y-3 border-t border-gray-200 pt-4">
								<div class="flex items-center justify-between">
									<div class="text-[11px] font-semibold tracking-wide text-gray-500 uppercase">
										Questions after this slide
									</div>
									{#if selectedLectureSlideQuestions.length > 0}
										<span
											class="flex h-5 min-w-5 items-center justify-center rounded-full bg-gray-900 px-1.5 text-[11px] font-semibold text-white"
										>
											{selectedLectureSlideQuestions.length}
										</span>
									{/if}
								</div>
								{#if selectedLectureSlideQuestions.length > 0}
									<div class="space-y-2">
										{#each selectedLectureSlideQuestions as question (question.client_id)}
											{@const questionNumber = lectureSlideQuestionNumber(question.client_id)}
											{@const questionMode = lectureSlideQuestionModeDetails[question.mode]}
											{@const QIcon = questionMode.icon}
											<button
												type="button"
												class="group flex w-full items-center gap-3 rounded-xl border border-gray-200 bg-white p-2.5 text-left transition-all duration-150 hover:border-gray-400 hover:shadow-sm"
												onclick={() => selectLectureSlideQuestion(question)}
											>
												<span
													class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-xs font-semibold text-gray-700"
												>
													Q{questionNumber}
												</span>
												<span class="min-w-0 flex-1">
													<span
														class="flex items-center gap-1.5 text-[11px] font-semibold text-gray-500"
														><QIcon class="h-3 w-3" /> {questionMode.label}</span
													>

													<span class="mt-0.5 block truncate text-sm text-gray-900">
														{question.question_text ||
															(question.mode === 'marker'
																? 'Marker only — the model will write this'
																: 'Untitled question')}
													</span>
												</span>

												<ArrowRightOutline
													class="h-4 w-4 shrink-0 text-gray-300 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-gray-500"
												/>
											</button>
										{/each}
									</div>
								{/if}
								<div class="space-y-2">
									<div class="text-[11px] font-semibold tracking-wide text-gray-400 uppercase">
										{selectedLectureSlideQuestions.length > 0 ? 'Add another' : 'Add a question'}
									</div>
									<div class="grid gap-2 sm:grid-cols-3">
										{#each Object.entries(lectureSlideQuestionModeDetails) as [mode, details] (mode)}
											{@const AddIcon = details.icon}
											<button
												type="button"
												disabled={preventEdits}
												title={details.description}
												onclick={() =>
													addLectureSlideQuestion(
														selectedLectureSlidePage?.position ?? 0,
														mode as api.LectureSlideQuestionDraftMode
													)}
												class="group relative flex flex-col gap-2 rounded-xl border border-gray-200 bg-white p-3 text-left transition-all duration-150 hover:border-gray-400 hover:shadow-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-gray-900/15 disabled:cursor-not-allowed disabled:opacity-60"
											>
												<span
													class="flex h-8 w-8 items-center justify-center rounded-lg bg-gray-100 text-gray-500 transition-colors group-hover:bg-gray-200"
												>
													<AddIcon class="h-4 w-4" />
												</span>
												<span class="block">
													<span class="block text-sm font-semibold text-gray-900"
														>{details.label}</span
													>
													<span class="mt-0.5 block text-[11px] font-medium text-gray-400"
														>{details.tagline}</span
													>
												</span>
												<PlusOutline
													class="absolute top-2.5 right-2.5 h-3.5 w-3.5 text-gray-300 transition-colors group-hover:text-gray-600"
												/>
											</button>
										{/each}
									</div>
								</div>
							</div>
						</div>
					{:else}
						<div class="flex min-h-[320px] items-center justify-center text-sm text-gray-500">
							Upload slides to edit slide content.
						</div>
					{/if}
				</div>
			</div>
			{#if lectureSlidePages.length > 0}
				<div
					class="min-w-0 border-b border-gray-200 bg-white px-4 pt-3 pb-2 lg:col-start-1 lg:border-t lg:border-r lg:border-b-0"
				>
					<div class="flex items-center justify-between px-1 pb-1.5">
						<span class="text-xs font-semibold text-gray-500 uppercase">Slides</span>
						<div class="flex items-center gap-3">
							{#if !preventEdits && selectedLectureSlidePage && !selectedLectureSlideQuestionClientId}
								<Button
									type="button"
									color="light"
									size="xs"
									disabled={uploadingLectureSlideMedia}
									onclick={openLectureSlideReplacementPicker}>Replace slide</Button
								>
							{/if}
							<span class="text-xs text-gray-400">
								{lectureSlidePages.length}
								{lectureSlidePages.length === 1 ? 'slide' : 'slides'}
							</span>
						</div>
					</div>
					<LectureSlideFilmstrip
						sourceUrl={lectureSlideSourceUrl}
						pages={lectureSlidePages}
						questions={lectureSlideQuestionDrafts}
						selectedPosition={selectedLectureSlidePosition}
						selectedQuestionClientId={selectedLectureSlideQuestionClientId}
						onSelectSlide={selectLectureSlide}
						onSelectQuestion={selectLectureSlideQuestion}
						onAddQuestion={preventEdits ? null : (position) => addLectureSlideQuestion(position)}
						onInsertMedia={preventEdits ? null : openLectureSlideMediaPicker}
						onReorder={preventEdits ? null : reorderLectureSlideContent}
					/>
				</div>
			{/if}
		</div>
		<svelte:fragment slot="footer">
			<div class="flex w-full justify-end">
				<Button type="button" color="light" onclick={() => (lectureSlideEditorOpen = false)}
					>Done</Button
				>
			</div>
		</svelte:fragment>
	</Modal>

	<form onsubmit={submitForm} bind:this={assistantForm}>
		<div class="mb-4">
			<Label class="pb-1" for="name">Name</Label>
			<Input id="name" name="name" bind:value={assistantName} disabled={preventEdits} />
		</div>
		<div class="mb-5">
			<Label class="pb-1" for="avatar">Avatar</Label>
			<Helper class="pb-2"
				>Upload a square PNG, JPEG, GIF, or WebP image up to {avatarMaxSizeLabel}. It will be
				cropped to a circle.</Helper
			>
			<div class="flex items-center gap-4">
				<div
					class="flex size-16 shrink-0 items-center justify-center overflow-hidden rounded-full bg-blue-light-30 text-blue-dark-40"
				>
					{#if displayedAvatarUrl}
						<img
							src={displayedAvatarUrl}
							alt={`${assistantName || 'Assistant'} avatar`}
							class="size-full object-cover"
						/>
					{:else}
						<ImageOutline class="size-7" />
					{/if}
				</div>
				{#if !preventEdits}
					<div class="flex flex-wrap gap-2">
						<label
							for="avatar"
							class="cursor-pointer rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-blue-dark-50 hover:bg-gray-50"
						>
							{displayedAvatarUrl ? 'Replace image' : 'Upload image'}
						</label>
						<input
							id="avatar"
							type="file"
							accept="image/png,image/jpeg,image/gif,image/webp"
							class="sr-only"
							onchange={handleAvatarChange}
						/>
						{#if displayedAvatarUrl}
							<Button type="button" color="light" size="sm" onclick={clearAvatar}>Remove</Button>
						{/if}
					</div>
				{/if}
			</div>
		</div>
		<div class="mb-4">
			<Label for="interactionMode">Interaction Mode</Label>
			<Helper class="pb-1"
				>Choose how users will primarily interact with this assistant.{#if showLectureModeOption && !data.isCreating}
					&nbsp;Lecture video mode cannot be changed after assistant creation.{/if}</Helper
			>
			<ButtonGroup>
				{#if !isEditingLectureAssistant && modelModes.chat}
					<RadioButton
						value="chat"
						bind:group={interactionMode}
						disabled={preventEdits}
						onchange={changeInteractionMode}
						class={`${preventEdits ? 'hover:bg-transparent' : ''} ${
							interactionMode === 'chat'
								? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200'
								: ''
						} select-none`}
					>
						<div class="flex flex-row items-center gap-2">
							{#if interactionMode === 'chat'}
								<MessageDotsSolid class="h-6 w-6" />
							{:else}
								<MessageDotsOutline class="h-6 w-6" />
							{/if}Chat mode
						</div>
					</RadioButton>
				{/if}
				{#if !isEditingLectureAssistant && modelModes.voice}
					<RadioButton
						value="voice"
						bind:group={interactionMode}
						disabled={preventEdits}
						onchange={changeInteractionMode}
						class={`${preventEdits ? 'hover:bg-transparent' : ''} ${
							interactionMode === 'voice'
								? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200'
								: ''
						} select-none`}
					>
						<div class="flex flex-row items-center gap-2">
							{#if interactionMode === 'voice'}
								<MicrophoneSolid class="h-5 w-5" />
							{:else}
								<MicrophoneOutline class="h-5 w-5" />
							{/if}Voice mode
						</div>
					</RadioButton>
				{/if}
				{#if showLectureModeOption && modelModes.chat}
					{@const lectureDisabled =
						lectureModeSelectionDisabled || !lectureVideoPolicy.can_select_mode_in_assistant_editor}
					<RadioButton
						value="lecture_video"
						bind:group={interactionMode}
						disabled={lectureDisabled}
						onchange={changeInteractionMode}
						class={`${lectureDisabled ? 'cursor-not-allowed !bg-gray-100 !text-gray-400 shadow-inner hover:bg-transparent' : ''} ${interactionMode === 'lecture_video' ? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200' : ''} select-none`}
						><div
							id="lecture-video-admin-tooltip"
							class="-mx-3 -my-2 flex flex-row items-center gap-2 px-3 py-2"
						>
							{#if interactionMode === 'lecture_video'}<ClapperboardPlaySolid
									class="h-5 w-5"
								/>{:else}<ClapperboardPlayOutline class="h-5 w-5" />{/if}Lecture Video mode
						</div></RadioButton
					>
					<RadioButton
						value="lecture_slides"
						bind:group={interactionMode}
						disabled={lectureDisabled}
						onchange={changeInteractionMode}
						class={`${lectureDisabled ? 'cursor-not-allowed !bg-gray-100 !text-gray-400 shadow-inner hover:bg-transparent' : ''} ${interactionMode === 'lecture_slides' ? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200' : ''} select-none`}
						><div
							id="lecture-slides-admin-tooltip"
							class="-mx-3 -my-2 flex flex-row items-center gap-2 px-3 py-2"
						>
							{#if interactionMode === 'lecture_slides'}<BookOpenSolid
									class="h-5 w-5"
								/>{:else}<BookOpenOutline class="h-5 w-5" />{/if}Lecture Slides mode
						</div></RadioButton
					>
				{/if}
			</ButtonGroup>
			{#if showLectureModeOption && modelModes.chat && lectureVideoPolicy.message}
				<Tooltip
					triggeredBy="#lecture-video-admin-tooltip"
					class="z-100 text-sm font-light"
					arrow={false}>{lectureModeTooltipText}</Tooltip
				>
				<Tooltip
					triggeredBy="#lecture-slides-admin-tooltip"
					class="z-100 text-sm font-light"
					arrow={false}>{lectureModeTooltipText}</Tooltip
				>
			{/if}
		</div>
		<div class="mb-4">
			<div class="flex flex-row flex-wrap items-center gap-2">
				<Label for="model" class="mb-0"
					>{isLectureMode
						? `Chat Model (${selectedModelRecord?.name || selectedModel})`
						: 'Model'}</Label
				>
				{#if showNewerModelsAvailableBadge}
					<DropdownBadge
						extraClasses="flex max-h-fit max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-blue-300 bg-gradient-to-b from-blue-50 to-blue-100 px-2 py-0 text-xs text-blue-800 normal-case"
						><span slot="name">Newer models available</span></DropdownBadge
					>
				{/if}
			</div>
			<Helper class="pb-1"
				>Select the model to use for this assistant. You can update your model selection at any
				time. See <a
					href="https://platform.openai.com/docs/models"
					rel="noopener noreferrer"
					target="_blank"
					class="underline">OpenAI's Documentation</a
				> for detailed descriptions of model capabilities.</Helper
			>
			{#if selectedModelUnavailable}
				<div
					role="alert"
					class="mb-2 flex flex-row items-center gap-4 rounded-lg border border-red-400 bg-gradient-to-b from-red-50 to-red-100 p-4 py-2 text-red-800"
				>
					<ExclamationCircleOutline class="h-8 w-8 text-red-800" strokeWidth="2" />
					<div class="flex flex-col">
						<span class="text-sm font-semibold">Your selected model is no longer available</span>
						<span class="text-xs">
							Your AI provider no longer serves <span class="font-semibold"
								>{selectedModelRecord?.name ?? selectedModel}</span
							>. This assistant cannot respond using this model.
							<span class="font-semibold"
								>Select an available model below and save your changes to restore this assistant.</span
							>
						</span>
					</div>
				</div>
			{:else if selectedModelDeprecated}
				<div
					class="mb-2 flex flex-row items-center gap-4 rounded-lg border border-amber-400 bg-gradient-to-b from-amber-50 to-amber-100 p-4 py-2 text-amber-800"
				>
					<ArchiveOutline class="h-8 w-8 text-amber-800" strokeWidth="1.5" />
					<div class="flex flex-col">
						<span class="text-sm font-semibold">Legacy Model</span>
						<span class="text-xs"
							>This model is no longer available for new assistants on PingPong. You can continue
							using it with this assistant, but you won't be able to switch back after saving a new
							model selection. <span class="font-semibold"
								>We recommend upgrading to one of the recommended models for the best experience.</span
							></span
						>
					</div>
				</div>
			{/if}
			{#if supportsVision && effectiveVisionSupportOverride === false}
				<div
					class="mb-2 flex flex-row items-center gap-4 rounded-lg border border-amber-400 bg-gradient-to-b from-amber-50 to-amber-100 p-4 py-2 text-amber-800"
				>
					<div class="relative flex h-8 w-12 items-center justify-center">
						<BanOutline class="absolute z-10 h-12 w-12 text-amber-600" strokeWidth="1.5" />
						<FileImageOutline class="h-8 w-8 text-stone-400" strokeWidth="1" />
					</div>
					<div class="flex flex-col">
						<span class="text-sm font-semibold">Vision capabilities are currently unavailable</span>
						<span class="text-xs"
							>Your AI Provider doesn't support Vision capabilities for this model. We are working
							on adding Vision support. You can still use supported image files with Code
							Interpreter.</span
						>
					</div>
				</div>
			{/if}
			<div class="flex flex-row gap-2">
				{#key selectedModel}
					<DropdownContainer
						footer
						placeholder={selectedModelName || 'Select a model...'}
						optionNodes={modelNodes}
						optionHeaders={modelHeaders}
						disabled={preventEdits}
						selectedOptionScrollAlign="keep-visible"
						topOverflowLabel="More models above"
						bind:selectedOption={selectedModel}
						bind:dropdownOpen
					>
						<DropdownHeader
							order={1}
							name="latest-models"
							colorClasses="from-orange-dark to-orange"
							topHeader>Models</DropdownHeader
						>
						<ModelDropdownOptions
							modelOptions={latestModelOptions}
							{selectedModel}
							{updateSelectedModel}
							headerClass="latest-models"
							bind:modelNodes
							bind:modelHeaders
						/>
						{#if versionedModelOptions.length > 0}
							<DropdownHeader
								order={2}
								name="versioned-models"
								colorClasses="from-blue-dark-40 to-blue-dark-30">Fixed Versions</DropdownHeader
							>
							<ModelDropdownOptions
								modelOptions={versionedModelOptions}
								{selectedModel}
								{updateSelectedModel}
								headerClass="versioned-models"
								bind:modelNodes
								bind:modelHeaders
								smallNameText
							/>
						{/if}
						<div slot="footer">
							<DropdownFooter
								colorClasses="from-gray-800 to-gray-600"
								hoverable
								hoverColorClasses="hover:from-gray-900 hover:to-gray-700"
								link="https://platform.openai.com/docs/models"
								><div class="flex flex-row justify-between">
									<div class="flex flex-row gap-2">
										<QuestionCircleSolid /> Unsure which model to choose? Check out OpenAI's documentation
									</div>
									<ArrowUpRightFromSquareOutline />
								</div></DropdownFooter
							>
						</div>
					</DropdownContainer>
				{/key}
				{#if allowVisionUpload}
					<Badge
						class="flex flex-row items-center gap-x-2 rounded-lg border px-2 py-0.5 text-xs normal-case {finalVisionSupport
							? 'border-green-400 bg-gradient-to-b from-emerald-100 to-emerald-200 text-green-800'
							: 'border-gray-100 bg-gray-50 text-gray-600'}"
						>{#if finalVisionSupport}<ImageOutline size="sm" />{:else}<CloseOutline
								size="sm"
							/>{/if}
						<div class="flex flex-col">
							<div>{finalVisionSupport ? 'Vision' : 'No Vision'}</div>
							<div>capabilities</div>
						</div></Badge
					>
				{/if}
			</div>
			{#if supportsReasoning}
				<div class="mt-4 flex items-start justify-between gap-6">
					<div>
						<Label for="reasoning-effort">Reasoning effort</Label>
						<Helper class="pb-1"
							>Select your desired reasoning effort, which gives the model guidance on how much time
							it should spend "reasoning" before creating a response to the prompt. {#if reasoningEffortLabels.length === 1}This
								model supports only <span class="font-mono">{reasoningEffortLabels[0]}</span>
								reasoning effort.{:else}You can specify one of
								{#each reasoningEffortLabels as label, idx (label)}
									<span class="font-mono">{label}</span>{idx < reasoningEffortLabels.length - 1
										? ', '
										: ''}
								{/each} for this setting, where <span class="font-mono">low</span> will favor speed,
								and <span class="font-mono">high</span> will favor more complete reasoning at the
								cost of slower responses. The default value is
								<span class="font-mono">{defaultReasoningLabel}</span>. Set reasoning effort to
								<span class="font-mono">none</span> for the non-thinking version of this model.{/if}
							{#if supportsTemperatureWithReasoningNone}Temperature controls become available only
								when reasoning effort is set to <span class="font-mono">none</span>.{/if}</Helper
						>
					</div>
					<select
						id="reasoning-effort"
						name="reasoning-effort"
						class="block w-40 shrink-0 rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 focus:border-blue-500 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
						bind:value={reasoningEffortValue}
						disabled={preventEdits || reasoningEffortLevels.length === 1}
					>
						{#each reasoningEffortLevels as level (level)}
							<option value={level}>{getReasoningEffortLabel(level)}</option>
						{/each}
					</select>
				</div>
			{/if}
		</div>

		<div class="col-span-2 mb-4">
			<Label for="description">Description</Label>
			<Helper class="pb-1"
				>Describe what this assistant does. This information is <strong>not</strong> included in the
				prompt, but <strong>is</strong> shown to users.</Helper
			>
			<Textarea
				id="description"
				name="description"
				bind:value={description}
				disabled={preventEdits}
			/>
		</div>

		{#if isLectureMode}
			{#if isLectureVideoMode}
				<div class="col-span-2 mb-4">
					<Label for="lecture_video_upload">Lecture Video</Label>
					<Helper class="pb-1"
						>Upload the video that students will watch and answer questions about.</Helper
					>
					{#if selectedLectureVideo && !uploadingLectureVideo}
						<div
							class="flex items-center justify-between rounded-lg border border-gray-200 bg-gray-50 px-4 py-3"
						>
							<div class="flex items-center gap-3">
								<div
									class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-blue-100"
								>
									<FileVideoOutline class="h-5 w-5 text-blue-600" />
								</div>
								<div>
									<div class="text-sm font-medium text-gray-900">
										{selectedLectureVideo.filename}
									</div>
									<div class="inline-flex items-center gap-1 text-xs text-gray-500">
										{selectedLectureVideo.status.charAt(0).toUpperCase() +
											selectedLectureVideo.status.slice(1)}
										{#if canRefreshCurrentLectureVideoStatus}
											<button
												type="button"
												class="rounded-full p-0.5 text-gray-500 hover:text-gray-700 disabled:cursor-not-allowed disabled:opacity-50"
												onclick={() => void refreshAssistantLectureVideoStatus()}
												disabled={refreshingLectureVideoStatus}
												aria-label="Refresh lecture video status"
												title="Refresh lecture video status"
											>
												{#if refreshingLectureVideoStatus}
													<Spinner color="gray" class="h-3 w-3" />
												{:else}
													<RefreshOutline class="h-3 w-3" />
												{/if}
											</button>
										{/if}
									</div>
									{#if selectedLectureVideo.error_message}
										<div class="text-xs text-red-600">{selectedLectureVideo.error_message}</div>
									{/if}
								</div>
							</div>
							{#if canUploadLectureVideo || (!data.isCreating && data.assistantId && currentLectureVideo && selectedLectureVideo?.id === currentLectureVideo.id && currentLectureVideo.status === 'failed')}
								<div class="flex items-center gap-2">
									{#if !data.isCreating && data.assistantId && currentLectureVideo && selectedLectureVideo?.id === currentLectureVideo.id && currentLectureVideo.status === 'failed'}
										<Button color="light" size="xs" onclick={retryLectureVideoProcessing}>
											Retry
										</Button>
									{/if}
									{#if canUploadLectureVideo}
										<label
											class="cursor-pointer rounded-lg px-3 py-1.5 text-sm font-medium text-gray-600 hover:bg-gray-200"
										>
											Replace
											<input
												type="file"
												accept="video/*"
												class="hidden"
												onchange={handleLectureVideoFileChange}
											/>
										</label>
									{/if}
								</div>
							{/if}
						</div>
					{:else}
						<ButtonGroup class="w-full md:w-auto">
							<InputAddon>
								<FileVideoOutline class="h-6 w-6" />
							</InputAddon>
							<Input
								id="lecture_video_upload"
								type="file"
								accept="video/*"
								disabled={!canUploadLectureVideo || uploadingLectureVideo}
								onchange={handleLectureVideoFileChange}
								defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right"
							/>
						</ButtonGroup>
						{#if uploadingLectureVideo}
							<Helper class="pt-1">Uploading...</Helper>
						{/if}
					{/if}
				</div>
			{/if}
			{#if isLectureSlideMode}
				<div class="col-span-2 mb-4">
					<Label for="lecture_slide_upload">Lecture Slides</Label>
					<Helper class="pb-1"
						>Upload the PDF students will view and hear narrated as a lesson.</Helper
					>
					{#if selectedLectureSlideDeck && !uploadingLectureSlides}
						<div
							class="flex flex-col gap-3 rounded-lg border border-gray-200 bg-gray-50 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
						>
							<div class="flex items-center gap-3">
								<div
									class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-blue-100"
								>
									<FilePdfOutline class="h-5 w-5 text-blue-600" />
								</div>
								<div>
									<div class="text-sm font-medium text-gray-900">
										{selectedLectureSlideDeck.filename}
									</div>
									<div class="inline-flex items-center gap-1 text-xs text-gray-500">
										{selectedLectureSlideDeck.status.charAt(0).toUpperCase() +
											selectedLectureSlideDeck.status.slice(1)}
										<span>&middot;</span>
										<span>{selectedLectureSlideDeck.slide_count} slides</span>
										{#if canRefreshCurrentLectureSlideStatus}
											<button
												type="button"
												class="rounded-full p-0.5 text-gray-500 hover:text-gray-700 disabled:cursor-not-allowed disabled:opacity-50"
												onclick={() => void refreshAssistantLectureSlideStatus()}
												disabled={refreshingLectureSlideStatus}
												aria-label="Refresh lecture slide status"
												title="Refresh lecture slide status"
											>
												{#if refreshingLectureSlideStatus}
													<Spinner color="gray" class="h-3 w-3" />
												{:else}
													<RefreshOutline class="h-3 w-3" />
												{/if}
											</button>
										{/if}
									</div>
									{#if selectedLectureSlideDeck.error_message}
										<div class="text-xs text-red-600">
											{selectedLectureSlideDeck.error_message}
										</div>
									{/if}
								</div>
							</div>
							<div class="flex items-center gap-2">
								{#if !data.isCreating && data.assistantId && currentLectureSlideDeck && selectedLectureSlideDeck?.id === currentLectureSlideDeck.id && currentLectureSlideDeck.status === 'failed'}
									<Button color="light" size="xs" onclick={retryLectureSlideProcessing}>
										Retry
									</Button>
								{/if}
								<Button
									type="button"
									color="light"
									size="xs"
									disabled={!selectedLectureSlideDeck}
									onclick={() => (lectureSlideEditorOpen = true)}>Edit Slides</Button
								>

								{#if canUploadLectureSlides}
									<label
										class="cursor-pointer rounded-lg px-3 py-1.5 text-sm font-medium text-gray-600 hover:bg-gray-200"
									>
										Replace
										<input
											type="file"
											accept="application/pdf,.pdf"
											class="hidden"
											onchange={handleLectureSlideFileChange}
										/>
									</label>
								{/if}
							</div>
						</div>
					{:else}
						<ButtonGroup class="w-full md:w-auto">
							<InputAddon>
								<FilePdfOutline class="h-6 w-6" />
							</InputAddon>
							<Input
								id="lecture_slide_upload"
								type="file"
								accept="application/pdf,.pdf"
								disabled={!canUploadLectureSlides || uploadingLectureSlides}
								onchange={handleLectureSlideFileChange}
								defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right"
							/>
						</ButtonGroup>
						{#if uploadingLectureSlides}
							<Helper class="pt-1">Uploading...</Helper>
						{/if}
					{/if}
				</div>
				<div class="col-span-2 mb-4">
					<div class="flex items-center justify-between gap-3">
						<div>
							<Label for="lecture_slide_additional_context_upload">Additional context</Label>
							<Helper class="pb-1"
								>Optional files used while generating slide questions, narration, and slide chat
								answers.</Helper
							>
						</div>
						<div class="text-xs text-gray-500">
							{humanSize(lectureSlideAdditionalContextTotalSize)} / {lectureSlideOpenAIInputFileMaxLabel}
						</div>
					</div>
					{#if lectureSlideAdditionalContextFiles.length > 0}
						<div class="mb-3 flex flex-col gap-2">
							{#each lectureSlideAdditionalContextFiles as contextFile (contextFile.id)}
								{@const contextFileEditsDisabled = preventEdits || uploadingLectureSlideContext}
								{@const usageModeEditable = usesLectureSlideContextFileUsageMode(
									contextFile.file_kind
								)}
								<div
									class="flex flex-col gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2 lg:flex-row lg:items-center lg:justify-between lg:gap-3"
								>
									<div class="min-w-0">
										<div class="truncate text-sm font-medium text-gray-900">
											{contextFile.filename}
										</div>
										<div class="truncate text-xs text-gray-500">
											{humanSize(contextFile.size)} &middot; {contextFile.content_type}
										</div>
										{#if contextFile.usage_note}
											<div class="truncate text-xs text-gray-500" title={contextFile.usage_note}>
												{contextFile.usage_note}
											</div>
										{/if}
									</div>
									<div class="flex shrink-0 flex-wrap items-center gap-2 lg:justify-end">
										<ButtonGroup>
											{#each LECTURE_SLIDE_CONTEXT_FILE_KIND_OPTIONS as kindOption (kindOption.value)}
												<RadioButton
													size="xs"
													name={`lecture-slide-context-kind-${contextFile.id}`}
													value={kindOption.value}
													group={contextFile.file_kind}
													disabled={contextFileEditsDisabled}
													onchange={() =>
														updateLectureSlideAdditionalContextFile(contextFile.id, {
															file_kind: kindOption.value
														})}
													class={`${contextFileEditsDisabled ? 'hover:bg-transparent' : ''} ${contextFile.file_kind === kindOption.value ? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200' : ''} select-none`}
													>{kindOption.label}</RadioButton
												>
											{/each}
										</ButtonGroup>
										<div id={`lecture-slide-context-usage-${contextFile.id}`}>
											<Select
												size="sm"
												class="w-40 p-2 text-xs disabled:cursor-not-allowed disabled:bg-gray-100"
												placeholder=""
												items={LECTURE_SLIDE_CONTEXT_FILE_USAGE_OPTIONS}
												value={contextFile.usage_mode}
												disabled={contextFileEditsDisabled || !usageModeEditable}
												aria-label={`How narration should use ${contextFile.filename}`}
												onchange={(event: Event) =>
													updateLectureSlideAdditionalContextFile(contextFile.id, {
														usage_mode: (event.currentTarget as HTMLSelectElement).value
													})}
											/>
										</div>
										<Tooltip
											triggeredBy={`#lecture-slide-context-usage-${contextFile.id}`}
											class="z-100 max-w-xs text-sm font-light"
											arrow={false}
										>
											{lectureSlideContextFileUsageHint(contextFile.file_kind)}
										</Tooltip>

										<Button
											type="button"
											color="light"
											size="xs"
											disabled={contextFileEditsDisabled}
											onclick={() => openLectureSlideContextInstructions(contextFile.id)}
										>
											{lectureSlideContextFileInstructionsLabel(contextFile.usage_note)}
										</Button>
										<Button
											type="button"
											color="light"
											size="xs"
											disabled={contextFileEditsDisabled}
											aria-label={`Remove ${contextFile.filename}`}
											title={`Remove ${contextFile.filename}`}
											onclick={() => removeLectureSlideAdditionalContextFile(contextFile.id)}
										>
											<TrashBinOutline class="h-4 w-4" />
										</Button>
									</div>
								</div>
							{/each}
						</div>
					{/if}
					<ButtonGroup class="w-full md:w-auto">
						<InputAddon>
							<FilePdfOutline class="h-6 w-6" />
						</InputAddon>
						<Input
							id="lecture_slide_additional_context_upload"
							type="file"
							multiple
							accept={lectureSlideAdditionalContextAccept}
							disabled={preventEdits || uploadingLectureSlideContext || !selectedLectureSlideDeck}
							onchange={handleLectureSlideAdditionalContextFileChange}
							defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right"
						/>
					</ButtonGroup>
					{#if uploadingLectureSlideContext}
						<Helper class="pt-1"
							>Uploading{lectureSlideContextUploadProgress
								? ` ${Math.round(lectureSlideContextUploadProgress)}%`
								: '...'}</Helper
						>
					{/if}
					<LectureSlideContextFileInstructionsModal
						bind:open={lectureSlideContextInstructionsModalOpen}
						filename={lectureSlideContextInstructionsFile?.filename || ''}
						instructions={lectureSlideContextInstructionsFile?.usage_note || ''}
						onSave={saveLectureSlideContextInstructions}
						onCancel={cancelLectureSlideContextInstructions}
					/>
				</div>
			{/if}
			<div class="col-span-2 mb-4">
				<div class="flex items-center gap-2">
					<Label for="voice_id">Voice ID</Label>
					{#if voiceId.trim().length > 0 && (voiceId.trim() === lastValidatedVoiceId || voiceId.trim() === currentVoiceId.trim())}
						<div class="flex items-center gap-1">
							<CheckCircleOutline class="h-4 w-4 text-green-600" />
							<span class="text-sm font-normal text-green-600">Validated</span>
						</div>
					{:else if voiceRequiresValidation}
						<div class="flex items-center gap-1">
							<ExclamationCircleOutline class="h-4 w-4 text-amber-600" />
							<span class="text-sm font-normal text-amber-600">Validate before saving</span>
						</div>
					{/if}
				</div>

				<Helper class="pb-1">
					Enter the ElevenLabs
					<span class="font-mono">voice_id</span>

					used for narration, then validate to hear a short sample.
				</Helper>

				<div class="flex flex-col gap-2 sm:flex-row sm:items-start">
					<div class="w-full">
						<Input
							id="voice_id"
							name="voice_id"
							autocomplete="off"
							placeholder="voice_id"
							bind:value={voiceId}
							disabled={preventEdits}
							defaultClass="block w-full disabled:cursor-not-allowed disabled:opacity-50 rtl:text-right font-mono"
						/>
					</div>
					<Button
						type="button"
						color="light"
						class="w-full shrink-0 sm:w-auto"
						disabled={preventEdits || validatingVoiceId || voiceId.trim().length === 0}
						onclick={() => validateLectureVideoVoice()}>Validate Voice</Button
					>
				</div>
				{#if validatingVoiceId}
					<Helper class="pt-2">Validating voice and generating sample...</Helper>
				{/if}
				{#if voiceValidationError}
					<div class="pt-2 text-sm text-red-700">{voiceValidationError}</div>
				{/if}
				{#if voiceSampleAudioSrc}
					<div class="pt-2">
						<div class="mb-1 text-sm text-gray-700">Sample phrase: "{voiceSampleText}"</div>
						<audio controls preload="auto" src={voiceSampleAudioSrc} class="w-full"></audio>
					</div>
				{/if}
			</div>
		{/if}
		{#if !isLectureMode}
			<div class="col-span-2 mb-4">
				<div class="flex flex-row items-end justify-between">
					<div>
						<Label for="instructions">Instructions</Label>
						<Helper class="pb-1"
							>This is the prompt the language model will use to generate responses.</Helper
						>
					</div>
					<Button
						class="mb-1 flex max-h-fit max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
						onclick={previewInstructions}
						type="button"
						disabled={$loading || uploadingFSPrivate || uploadingCIPrivate}
					>
						Preview
					</Button>
				</div>
				<Textarea
					id="instructions"
					name="instructions"
					rows={6}
					bind:value={instructions}
					disabled={preventEdits}
				/>
			</div>
		{/if}
		{#if !isLectureMode}
			<div class="col-span-2 mb-4">
				<Checkbox id="hide_prompt" name="hide_prompt" disabled={preventEdits} checked={hidePrompt}
					>Hide Prompt</Checkbox
				>
				<Helper
					>Hide the prompt from other users. When checked, only the moderation team and the
					assistant's creator will be able to see this prompt.</Helper
				>
			</div>
			<div class="col-span-2 mb-4">
				{#if interactionMode === 'chat'}
					<Label>Formatting and visualizations</Label>
					<Helper
						>Choose which options the assistant should use. Your prompt will be enhanced with
						instructions for each enabled option. Click "Preview" to see the full prompt.</Helper
					>
					<div class="mt-2 flex flex-col gap-y-2">
						<Checkbox
							id="use_latex"
							name="use_latex"
							disabled={preventEdits}
							bind:checked={useLatex}>Use LaTeX</Checkbox
						>
						<Checkbox
							id="use_mermaid"
							name="use_mermaid"
							disabled={preventEdits}
							bind:checked={useMermaid}>Use Mermaid</Checkbox
						>
						<Checkbox id="use_svg" name="use_svg" disabled={preventEdits} bind:checked={useSvg}
							>Use SVG</Checkbox
						>
					</div>
				{:else}
					<div class="flex flex-col gap-y-1">
						<Badge
							class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
						>
							<CloseOutline size="sm" />

							<div>No formatting and visualizations for assistant responses</div>
						</Badge>

						<Helper>
							This interaction mode does not support LaTeX, Mermaid, or SVG formatting for assistant
							responses. To use these options, switch to Chat mode.
						</Helper>
					</div>
				{/if}
			</div>
		{/if}
		<div class="col-span-2 mb-4">
			<Label for="tools">Tools</Label>
			<Helper>Select tools available to the assistant when generating a response.</Helper>
		</div>
		{#if lowestReasoningToolsWarning}
			<div class="col-span-2 mb-3">
				<div
					class="flex flex-row items-center justify-between gap-x-4 rounded-lg border border-amber-400 bg-gradient-to-b from-amber-50 to-amber-100 p-3 text-amber-800"
				>
					<div class="flex flex-row items-center gap-x-3">
						<LightbulbSolid size="md" class="shrink-0" />
						<div class="flex flex-col text-xs">
							<span class="font-bold">Tool reliability may be reduced</span>
							<span
								>The current <span class="font-mono">none</span> reasoning effort prioritizes speed, which
								can impact the reliability of tool calls. You can adjust this setting in Advanced Options.</span
							>
						</div>
					</div>
					<Button
						size="xs"
						color="light"
						class="shrink-0 border-amber-400 bg-white/60 px-3 py-0.5 text-amber-900 hover:bg-white"
						disabled={preventEdits}
						onclick={async () => {
							if (!advancedOptionsOpen) {
								advancedOptionsOpen = true;
								await tick();
								await new Promise((resolve) => setTimeout(resolve, 150));
							}
							const el = document.getElementById('reasoning-effort');
							if (el) {
								el.scrollIntoView({ behavior: 'smooth', block: 'center' });
							}
						}}>Adjust</Button
					>
				</div>
			</div>
		{/if}
		{#if !isLectureMode}
			{#if !supportsFileSearch}
				<div class="col-span-2 mb-3">
					<div class="flex flex-col gap-y-1">
						<Badge
							class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
							><CloseOutline size="sm" />
							<div>No File Search capabilities</div>
						</Badge>
						<Helper
							>This model does not support File Search capabilities. To use File Search, select a
							different model.</Helper
						>
					</div>
				</div>
			{:else if supportsFileSearch && lowestReasoningDisablesTools}
				<div class="col-span-2 mb-3">
					<div class="flex flex-col gap-y-1">
						<Badge
							class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
							><CloseOutline size="sm" />
							<div>
								No File Search capabilities in {lowestReasoningEffortLabel} reasoning effort
							</div>
						</Badge>
						<Helper
							>{lowestReasoningEffortLabel} reasoning effort does not support File Search capabilities.
							To use File Search, select a higher reasoning effort level.</Helper
						>
					</div>
				</div>
			{:else}
				<div class="col-span-2 mb-4">
					<Checkbox
						id={fileSearchMetadata.value}
						name={fileSearchMetadata.value}
						checked={supportsFileSearch && (fileSearchToolSelect || false)}
						disabled={!supportsFileSearch || preventEdits}
						onchange={() => {
							fileSearchToolSelect = !fileSearchToolSelect;
						}}>{fileSearchMetadata.name}</Checkbox
					>
					<Helper>{fileSearchMetadata.description}</Helper>
				</div>
			{/if}
			<div class="col-span-2 mb-4">
				{#if !supportsCodeInterpreter}
					<div class="flex flex-col gap-y-1">
						<Badge
							class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
							><CloseOutline size="sm" />
							<div>No Code Interpreter capabilities</div>
						</Badge>
						<Helper
							>This model does not support Code Interpreter capabilities. To use Code Interpreter,
							select a different model.</Helper
						>
					</div>
				{:else if supportsCodeInterpreter && lowestReasoningDisablesTools}
					<div class="col-span-2 mb-3">
						<div class="flex flex-col gap-y-1">
							<Badge
								class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
								><CloseOutline size="sm" />
								<div>
									No Code Interpreter capabilities in {lowestReasoningEffortLabel} reasoning effort
								</div>
							</Badge>
							<Helper
								>{lowestReasoningEffortLabel} reasoning effort does not support Code Interpreter capabilities.
								To use Code Interpreter, select a higher reasoning effort level.</Helper
							>
						</div>
					</div>
				{:else}
					<Checkbox
						id={codeInterpreterMetadata.value}
						name={codeInterpreterMetadata.value}
						disabled={preventEdits || !supportsCodeInterpreter}
						checked={supportsCodeInterpreter && (codeInterpreterToolSelect || false)}
						onchange={() => {
							codeInterpreterToolSelect = !codeInterpreterToolSelect;
						}}>{codeInterpreterMetadata.name}</Checkbox
					>
					<Helper>{codeInterpreterMetadata.description}</Helper>
				{/if}
			</div>
		{/if}
		{#if !data?.enforceClassicAssistants}
			<div class="col-span-2 mb-4">
				{#if (data.isCreating && createClassicAssistant) || (!data.isCreating && assistantVersion !== 3)}
					<div class="col-span-2 mb-3">
						<div class="flex flex-col gap-y-1">
							<Badge
								class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
								><CloseOutline size="sm" />
								<div>No Web Search capabilities in Classic Assistants</div>
							</Badge>
							<Helper
								>Classic Assistants do not support Web Search capabilities. To use Web Search,
								create a Next-Gen Assistant.</Helper
							>
						</div>
					</div>
				{:else if !supportsWebSearch}
					<div class="flex flex-col gap-y-1">
						<Badge
							class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
							><CloseOutline size="sm" />
							<div>No Web Search capabilities</div>
						</Badge>
						<Helper
							>This model does not support Web Search capabilities. To use Web Search, select a
							different model.</Helper
						>
					</div>
				{:else if supportsWebSearch && lowestReasoningDisablesTools}
					<div class="col-span-2 mb-3">
						<div class="flex flex-col gap-y-1">
							<Badge
								class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
								><CloseOutline size="sm" />
								<div>
									No Web Search capabilities in {lowestReasoningEffortLabel} reasoning effort
								</div>
							</Badge>
							<Helper
								>{lowestReasoningEffortLabel} reasoning effort does not support Web Search capabilities.
								To use Web Search, select a higher reasoning effort level.</Helper
							>
						</div>
					</div>
				{:else}
					<Checkbox
						id={webSearchMetadata.value}
						name={webSearchMetadata.value}
						disabled={preventEdits || !supportsWebSearch}
						checked={supportsWebSearch && (webSearchToolSelect || false)}
						onchange={() => {
							webSearchToolSelect = !webSearchToolSelect;
						}}
					>
						<div class="flex flex-wrap gap-1.5"><div>{webSearchMetadata.name}</div></div>
					</Checkbox>

					<Helper>{webSearchMetadata.description}</Helper>
				{/if}
			</div>
		{/if}
		{#if !isLectureMode}
			{#if !data?.enforceClassicAssistants}
				<div class="col-span-2 mb-4">
					{#if (data.isCreating && createClassicAssistant) || (!data.isCreating && assistantVersion !== 3)}
						<div class="col-span-2 mb-3">
							<div class="flex flex-col gap-y-1">
								<Badge
									class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
									><CloseOutline size="sm" />
									<div>No MCP Server capabilities in Classic Assistants</div>
								</Badge>
								<Helper
									>Classic Assistants do not support MCP Server capabilities. To use MCP Server,
									create a Next-Gen Assistant.</Helper
								>
							</div>
						</div>
					{:else if !supportsMCPServer}
						<div class="flex flex-col gap-y-1">
							<Badge
								class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
								><CloseOutline size="sm" />
								<div>No MCP Server capabilities</div>
							</Badge>
							<Helper
								>This model does not support MCP Server capabilities. To use MCP Server, select a
								different model.</Helper
							>
						</div>
					{:else if supportsMCPServer && lowestReasoningDisablesTools}
						<div class="col-span-2 mb-3">
							<div class="flex flex-col gap-y-1">
								<Badge
									class="flex max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
									><CloseOutline size="sm" />
									<div>
										No MCP Server capabilities in {lowestReasoningEffortLabel} reasoning effort
									</div>
								</Badge>
								<Helper
									>{lowestReasoningEffortLabel} reasoning effort does not support MCP Server capabilities.
									To use MCP Server, select a higher reasoning effort level.</Helper
								>
							</div>
						</div>
					{:else}
						<Checkbox
							id={mcpServerMetadata.value}
							name={mcpServerMetadata.value}
							disabled={preventEdits || !supportsMCPServer}
							checked={supportsMCPServer && (mcpServerToolSelect || false)}
							onchange={() => {
								mcpServerToolSelect = !mcpServerToolSelect;
							}}
							><div class="flex flex-wrap gap-1.5">
								<div>{mcpServerMetadata.name}</div>
								<DropdownBadge
									extraClasses="border-amber-400 from-amber-100 to-amber-200 text-amber-800 py-0 px-1"
									><span slot="name">Preview</span></DropdownBadge
								>
							</div></Checkbox
						>
						<Helper>{mcpServerMetadata.description}</Helper>
					{/if}
				</div>
			{/if}

			{#if fileSearchToolSelect && supportsFileSearch && !lowestReasoningDisablesTools}
				<div class="col-span-2 mb-4">
					<Label for="selectedFileSearchFiles">{fileSearchMetadata.name} Files</Label>
					<Helper class="pb-1"
						>Select which files this assistant should use for {fileSearchMetadata.name}. You can
						select up to {fileSearchMetadata.max_count} files. You can also upload private files specific
						to this assistant. If you want to make files available for the entire group, upload them in
						the Manage Group page.</Helper
					>
					<MultiSelectWithUpload
						name="selectedFileSearchFiles"
						items={fileSearchOptions}
						bind:value={selectedFileSearchFiles}
						disabled={$loading ||
							!handleUpload ||
							uploadingFSPrivate ||
							preventEdits ||
							!supportsFileSearch}
						privateFiles={allFSPrivateFiles}
						uploading={uploadingFSPrivate}
						upload={handleUpload}
						accept={data.uploadInfo.fileTypes({
							file_search: true,
							code_interpreter: false,
							vision: false
						})}
						maxSize={data.uploadInfo.class_file_max_size}
						maxCount={fileSearchMetadata.max_count}
						uploadType="File Search"
						on:error={(e) => sadToast(e.detail.message)}
						on:change={handleFSPrivateFilesChange}
						on:delete={removePrivateFiles}
					/>
				</div>
			{/if}

			{#if codeInterpreterToolSelect && supportsCodeInterpreter && !lowestReasoningDisablesTools}
				<div class="col-span-2 mb-4">
					<Label for="selectedCodeInterpreterFiles">{codeInterpreterMetadata.name} Files</Label>
					<Helper class="pb-1"
						>Select which files this assistant should use for {codeInterpreterMetadata.name}. You
						can select up to {codeInterpreterMetadata.max_count} files. You can also upload private files
						specific to this assistant. If you want to make files available for the entire group, upload
						them in the Manage Group page.</Helper
					>
					<MultiSelectWithUpload
						name="selectedCodeInterpreterFiles"
						items={codeInterpreterOptions}
						bind:value={selectedCodeInterpreterFiles}
						disabled={$loading ||
							!handleUpload ||
							uploadingCIPrivate ||
							preventEdits ||
							!supportsCodeInterpreter}
						privateFiles={allCIPrivateFiles}
						uploading={uploadingCIPrivate}
						upload={handleUpload}
						accept={data.uploadInfo.fileTypes({
							file_search: false,
							code_interpreter: true,
							vision: false
						})}
						maxSize={data.uploadInfo.class_file_max_size}
						maxCount={codeInterpreterMetadata.max_count}
						uploadType="Code Interpreter"
						on:error={(e) => sadToast(e.detail.message)}
						on:change={handleCIPrivateFilesChange}
						on:delete={removePrivateFiles}
					/>
				</div>
			{/if}

			{#if mcpServerToolSelect && supportsMCPServer && !lowestReasoningDisablesTools}
				<div class="col-span-2 mb-4">
					<Label for="mcpServers">MCP Server Configuration</Label>
					<Helper class="pb-1"
						>Configure which remote MCP servers this assistant can use. In addition to built-in
						tools you make available to the assistant, you can give assistants new capabilities
						using remote MCP servers. These tools give the assistant the ability to connect to and
						control external services when needed to respond to a user's prompt.
					</Helper>
					<div class="mt-4 rounded-2xl border border-gray-200 bg-white">
						<div
							class="flex flex-col gap-3 border-b border-gray-200 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
						>
							<div class="text-sm font-semibold text-gray-900">Configured servers</div>
							<Button
								type="button"
								size="xs"
								color="light"
								class="w-fit"
								onclick={() => (showMCPServerModal = true)}
								disabled={preventEdits}>Add MCP Server</Button
							>
						</div>
						<div
							class="hidden border-b border-gray-100 px-4 py-2 text-xs tracking-[0.14em] text-gray-500 uppercase sm:grid sm:grid-cols-12 sm:gap-3"
						>
							<div class="sm:col-span-4">Server Name</div>
							<div class="sm:col-span-4">URL</div>
							<div class="sm:col-span-2">Authentication</div>
							<div class="text-center sm:col-span-1">Enabled</div>
							<div class="text-right sm:col-span-1">Actions</div>
						</div>
						{#if mcpServersLocal.length === 0}
							<div class="px-4 py-6 text-sm text-gray-500">No MCP servers configured yet.</div>
						{:else}
							{#each mcpServersLocal as server, index (index)}
								<div class="border-t border-gray-100 px-4 py-3">
									<div class="flex flex-col gap-3 sm:grid sm:grid-cols-12 sm:items-center sm:gap-3">
										<div class="sm:col-span-4">
											<div class="truncate text-sm text-gray-700" title={server.display_name}>
												{server.display_name}
											</div>
										</div>
										<div class="sm:col-span-4">
											<div class="truncate text-sm text-gray-700" title={server.server_url}>
												{server.server_url}
											</div>
										</div>
										<div class="sm:col-span-2">
											<div class="text-sm text-gray-600">{mcpAuthTypeLabels[server.auth_type]}</div>
										</div>
										<div class="sm:col-span-1 sm:text-center">
											<input
												type="checkbox"
												class="h-4 w-4 rounded border-gray-300 text-blue-dark-40 focus:ring-blue-dark-40 disabled:opacity-50"
												bind:checked={server.enabled}
												disabled={preventEdits}
												aria-label="Enable MCP server"
											/>
										</div>
										<div class="flex flex-wrap items-center gap-2 sm:col-span-1 sm:justify-end">
											<Button
												type="button"
												size="xs"
												color="light"
												class="w-fit"
												onclick={() => {
													mcpServerEditIndex = index;
													showMCPServerModal = true;
												}}
												disabled={preventEdits}>Edit</Button
											>
											<Button
												type="button"
												size="xs"
												color="light"
												class="w-fit text-red-600"
												onclick={() => removeServer(index)}
												disabled={preventEdits}>Remove</Button
											>
										</div>
									</div>
								</div>
							{/each}
						{/if}
					</div>
				</div>
			{/if}
		{/if}

		<div class="col-span-2 mb-4">
			<Checkbox
				id="published"
				disabled={!canPublish && !isPublished}
				name="published"
				checked={isPublished}>Publish</Checkbox
			>
			{#if !canPublish}
				<Helper
					>You do not have permissions to change the published status of this assistant. Contact
					your administrator if you need to share this assistant.</Helper
				>
			{:else}
				<Helper
					>By default only you can see and interact with this assistant. If you would like to share
					the assistant with the rest of your group, select this option.</Helper
				>
			{/if}
		</div>

		{#if effectiveVisionSupportOverride === false && !isLectureMode}
			<div class="col-span-2 mb-4">
				<Checkbox
					id="use_image_descriptions"
					name="use_image_descriptions"
					class="mb-1"
					checked={useImageDescriptions}
					><div class="flex flex-row gap-1.5">
						<div>Enable Vision capabilities through Image Descriptions</div>
						<DropdownBadge
							extraClasses="border-amber-400 from-amber-100 to-amber-200 text-amber-800 py-0 px-1"
							><span slot="name">Experimental</span></DropdownBadge
						>
					</div></Checkbox
				>
				<Helper
					>Your AI Provider doesn't support direct image analysis for this model. Enable this option
					to try a new experimental feature that uses image descriptions to provide Vision
					capabilities. This feature is still under active development and might produce unexpected
					or inaccurate results. To share your thoughts or report any issues, <a
						href="https://airtable.com/appR9m6YfvPTg1H3d/pagS1VLdLrPSbeqoN/form"
						class="underline"
						rel="noopener noreferrer"
						target="_blank">use this form</a
					>.
				</Helper>
			</div>
		{/if}

		<div class="my-5 w-full">
			<Accordion>
				<AccordionItem
					bind:open={advancedOptionsOpen}
					paddingDefault="px-5 py-3"
					defaultClass="px-6 py-4 flex items-center justify-between w-full font-medium text-left rounded-sm border-gray-200 dark:border-gray-700"
					activeClass="rounded-b-none"
					borderOpenClass="rounded-b-lg border-s border-e"
				>
					<span slot="header"
						><div class="flex flex-row items-center space-x-2 py-0">
							<div><CogOutline size="md" strokeWidth="2" /></div>
							<div class="text-sm">Advanced Options</div>
						</div></span
					>
					<div class="flex flex-col gap-4 px-1">
						{#if isLectureSlideMode}
							<div>
								<Label for="lecture-generation-model">Material Creation Model</Label>
								<Helper class="pb-1"
									>Select the model used to create slide narration and questions.</Helper
								>
								<select
									id="lecture-generation-model"
									bind:value={lectureGenerationModel}
									disabled={preventEdits}
									class="block w-full rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 disabled:cursor-not-allowed disabled:opacity-60"
								>
									<option value=""
										>Use Chat Model ({selectedModelRecord?.name || selectedModel})</option
									>
									{#if lectureGenerationModel && !generationModels.some((model) => model.id === lectureGenerationModel)}
										<option value={lectureGenerationModel}
											>{lectureGenerationModel} (Saved Model)</option
										>
									{/if}
									{#each generationModels as model (model.id)}
										<option value={model.id}>{modelNameDict[model.id]}</option>
									{/each}
								</select>
							</div>
						{:else if isLectureVideoMode}
							{@const effectiveGeminiModelName =
								data.geminiModels?.models.find((model) => model.id === lectureGeminiModel)?.name ||
								(lectureGeminiModel === data.geminiModels?.default_model.id
									? data.geminiModels.default_model.name
									: null) ||
								'Saved Model'}
							<div>
								<Label for="lecture-gemini-model">Material Creation Model</Label>
								<Helper class="pb-1"
									>Select the Google model used to analyze the video and create questions.</Helper
								>
								<select
									id="lecture-gemini-model"
									bind:value={lectureGeminiModel}
									disabled={preventEdits}
									class="block w-full rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 disabled:cursor-not-allowed disabled:opacity-60"
								>
									{#if !data.geminiModels?.models.some((model) => model.id === lectureGeminiModel)}
										<option value={lectureGeminiModel}>{effectiveGeminiModelName}</option>
									{/if}
									{#each data.geminiModels?.models || [] as model (model.id)}
										<option value={model.id}>{model.name}</option>
									{/each}
								</select>
								{#if data.geminiModelsLoadError}
									<Helper class="mt-1" color="red">{data.geminiModelsLoadError}</Helper>
								{:else if data.geminiModels?.models.length === 0}
									<Helper class="mt-1"
										>No supported Google models are available. Check the group's Gemini credential.</Helper
									>
								{/if}
							</div>
						{/if}
						{#if isLectureMode}
							{@const haveInstructionsChanged =
								normalizeNewlines(instructions) !==
									normalizeNewlines(
										isLectureVideoMode
											? lectureVideoDefaultInstructions
											: lectureSlideDefaultInstructions
									) &&
								!!(isLectureVideoMode
									? lectureVideoDefaultInstructions
									: lectureSlideDefaultInstructions)}
							<div class="col-span-2 mb-1">
								<div class="flex flex-row items-end justify-between">
									<div>
										<div class="flex items-center gap-2">
											<Label for="instructions" class="mb-0"
												><div class="flex flex-row gap-1">
													<div>Chat Instructions</div>
													{#if haveInstructionsChanged}<div>&middot;</div>
														<div class="text-gray-500">
															Different from latest default prompt
														</div>{/if}
												</div></Label
											>
										</div>
										<Helper class="pb-1"
											>Used to generate responses to questions asked during lecture.</Helper
										>
									</div>
									<div class="flex items-center gap-3 pb-1">
										<button
											type="button"
											class="text-xs text-blue-800 hover:underline disabled:cursor-not-allowed disabled:text-gray-400 disabled:no-underline"
											disabled={preventEdits ||
												!haveInstructionsChanged ||
												$loading ||
												uploadingFSPrivate ||
												uploadingCIPrivate}
											onclick={() => {
												instructions = isLectureVideoMode
													? lectureVideoDefaultInstructions
													: lectureSlideDefaultInstructions;
											}}>Switch to latest default</button
										>
										<Button
											class="flex max-h-fit max-w-fit shrink-0 flex-row items-center gap-x-2 rounded-lg border border-gray-400 bg-gradient-to-b from-gray-100 to-gray-200 px-2 py-0.5 text-xs text-gray-800 normal-case"
											onclick={previewInstructions}
											type="button"
											disabled={$loading || uploadingFSPrivate || uploadingCIPrivate}
										>
											Preview
										</Button>
									</div>
								</div>
								<Textarea
									id="instructions"
									name="instructions"
									rows={6}
									bind:value={instructions}
									disabled={preventEdits}
								/>
							</div>

							<div class="col-span-2 mb-1">
								<div class="flex items-end justify-between gap-3">
									<div>
										<Label for="lecture-check-instructions"
											>Open-Ended Answer Evaluation Instructions</Label
										>
										<Helper class="pb-1"
											>Used to evaluate and guide students through open-ended learning checks.</Helper
										>
									</div>
									<button
										type="button"
										class="shrink-0 pb-1 text-xs text-blue-800 hover:underline disabled:cursor-not-allowed disabled:text-gray-400 disabled:no-underline"
										disabled={preventEdits ||
											lectureCheckInstructions === defaultCheckInstructions ||
											!defaultCheckInstructions}
										onclick={() => {
											lectureCheckInstructions = defaultCheckInstructions;
										}}>Switch to latest default</button
									>
								</div>
								<Textarea
									id="lecture-check-instructions"
									minlength={3}
									required
									rows={8}
									maxlength={20000}
									bind:value={lectureCheckInstructions}
									disabled={preventEdits}
								/>
							</div>

							{#if isLectureVideoMode}
								{#if canGenerateLectureVideoManifest}
									<hr />

									<div class="col-span-2 mb-1">
										<div class="flex items-end justify-between gap-3">
											<div>
												<div class="flex items-center gap-2">
													<Label
														for="generation_prompt"
														class="mb-0 text-gray-800 contrast-100 grayscale-0"
													>
														<div class="flex flex-row gap-1">
															<div>Generation Instructions</div>

															{#if generationPromptEdited}
																<div>&middot;</div>
																<div class="text-gray-500">Edited from default</div>
															{/if}
														</div>
													</Label>
												</div>

												<Helper class="pb-1">Used to generate knowledge checks.</Helper>
											</div>
											<button
												type="button"
												class="pb-1 text-xs text-blue-800 hover:underline disabled:cursor-not-allowed disabled:text-gray-400 disabled:no-underline"
												disabled={preventEdits ||
													overwriteManifest ||
													generationPrompt === lectureVideoDefaultGenerationPrompt}
												onclick={() => {
													generationPrompt = lectureVideoDefaultGenerationPrompt;
												}}>Reset to default</button
											>
										</div>
										<Textarea
											id="generation_prompt"
											name="generation_prompt"
											rows={10}
											bind:value={generationPrompt}
											disabled={preventEdits || overwriteManifest}
											class="text-sm"
										/>
									</div>

									<div class="col-span-2 mb-1">
										<div class="flex items-center justify-between gap-3">
											<Label
												for="video_description_duration_ms"
												class="mb-0 text-gray-800 contrast-100 grayscale-0"
												>Video Description Length</Label
											>
											<span class="text-sm font-medium text-gray-700"
												>{videoDescriptionDurationMs / 1000} seconds</span
											>
										</div>
										<Helper class="pb-1">
											{overwriteManifest
												? 'Available only when generating the manifest automatically.'
												: 'Used for each generated visual description segment.'}
										</Helper>
										<Range
											id="video_description_duration_ms"
											name="video_description_duration_ms"
											min={MIN_VIDEO_DESCRIPTION_DURATION_MS}
											max={MAX_VIDEO_DESCRIPTION_DURATION_MS}
											step={VIDEO_DESCRIPTION_DURATION_STEP_MS}
											bind:value={videoDescriptionDurationMs}
											disabled={preventEdits || overwriteManifest}
											class="appearance-auto"
										/>
										<div class="mt-1 flex justify-between text-xs text-gray-500">
											<span>{MIN_VIDEO_DESCRIPTION_DURATION_MS / 1000}s</span>
											<span>{MAX_VIDEO_DESCRIPTION_DURATION_MS / 1000}s</span>
										</div>
									</div>
								{/if}

								<hr />

								<div class="col-span-2 mb-1">
									<div class="flex items-center justify-between gap-3">
										<Label
											for="lecture_video_manifest"
											class="mb-0 text-gray-800 contrast-100 grayscale-0"
											>Lecture Video Manifest</Label
										>
										{#if canGenerateLectureVideoManifest}
											<Checkbox bind:checked={overwriteManifest} disabled={preventEdits}
												>Overwrite manifest</Checkbox
											>
										{/if}
									</div>
									<Helper class="pb-1"
										>{overwriteManifest
											? 'Provide a custom manifest to use for this lecture video.'
											: 'Preview the manifest for this lecture video.'}</Helper
									>
									{#if overwriteManifest}
										<Helper class="pb-1">
											In spoken intro and feedback fields, use
											<span class="font-mono">{LECTURE_PRONUNCIATION_EXAMPLE}</span> to display “lead”
											and pronounce it “leed.” Words or phrases are supported on either side of the arrow.
										</Helper>
									{/if}
									{#if canGenerateLectureVideoManifest && originalOverwriteManifest && !overwriteManifest}
										<Helper class="pb-1 text-yellow-700">
											You previously provided a custom manifest for this lecture video. On save,
											your custom manifest will be replaced.
										</Helper>
									{/if}
									{#if canGenerateLectureVideoManifest}
										<div class="mb-2 text-sm">
											{#if manifestGenerationInFlight}
												<span>Generating...</span>
											{:else if lastManifestRunFailed}
												<span class="text-red-700"
													>Generation failed: {manifestGenerationStatus?.error_message ||
														'Unknown error'}</span
												>
											{:else if manifestGenerationStatus?.finished_at}
												<span
													>Last generated {new Date(
														manifestGenerationStatus.finished_at
													).toLocaleString()}</span
												>
											{/if}
										</div>
									{/if}
									{#if canRegenerateLectureVideo}
										<div class="mb-2 flex flex-col gap-2 text-sm text-gray-600">
											<div class="flex flex-wrap items-center gap-3">
												<button
													type="button"
													class={`${lectureVideoAudioRegenerateButtonPressed ? 'border-blue-300 bg-blue-100 font-semibold text-blue-800 shadow-inner shadow-blue-200' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'} inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-70`}
													disabled={preventEdits ||
														manifestGenerationInFlight ||
														lectureVideoAudioTriggeredByFormChanges ||
														lectureVideoSaveTriggersGeneration ||
														regenerateRequested}
													aria-pressed={lectureVideoAudioRegenerateButtonPressed}
													onclick={() => {
														regenerateAudioRequested = !regenerateAudioRequested;
													}}
												>
													<RefreshOutline class="h-3 w-3" />
													<span>{lectureVideoAudioRegenerateButtonLabel}</span>
												</button>
												<span class="text-xs text-gray-600"
													>{lectureVideoAudioRegenerateHelperText}</span
												>
											</div>
											{#if canGenerateLectureVideoManifest && !overwriteManifest}
												<div class="flex flex-wrap items-center gap-3">
													<button
														type="button"
														class={`${lectureVideoManifestRegenerateButtonPressed ? 'border-blue-300 bg-blue-100 font-semibold text-blue-800 shadow-inner shadow-blue-200' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'} inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-70`}
														disabled={preventEdits ||
															manifestGenerationInFlight ||
															lectureVideoGenerationTriggeredByFormChanges}
														aria-pressed={lectureVideoManifestRegenerateButtonPressed}
														onclick={() => {
															regenerateRequested = !regenerateRequested;
														}}
													>
														<RefreshOutline class="h-3 w-3" />
														<span>{lectureVideoManifestRegenerateButtonLabel}</span>
													</button>
													<span class="text-xs text-gray-600"
														>{lectureVideoManifestRegenerateHelperText}</span
													>
												</div>
											{/if}
										</div>
									{/if}
									{#if lectureVideoChatUnavailable}
										<Helper class="pb-2 text-yellow-700">
											Provide a manifest with word-level transcription (Version 2 or 3) to enable
											lecture chat.
										</Helper>
									{/if}
									<Textarea
										id="lecture_video_manifest"
										name="lecture_video_manifest"
										rows={14}
										bind:value={lectureVideoManifestJson}
										disabled={preventEdits || !overwriteManifest}
										class="font-mono text-xs"
									/>
								</div>
							{/if}

							{#if isLectureSlideMode}
								<hr />
								<div class="col-span-2 mb-1">
									<div class="flex items-end justify-between gap-3">
										<div>
											<div class="flex items-center gap-2">
												<Label for="slide_generation_prompt" class="mb-0 text-gray-800">
													<div class="flex flex-row gap-1">
														<div>Question Generation Instructions</div>

														{#if slideGenerationPromptEditedFromDefault}
															<div>&middot;</div>
															<div class="text-gray-500">Edited from default</div>
														{/if}
													</div>
												</Label>
											</div>
											<Helper class="pb-1"
												>Used to generate knowledge checks for the slide lesson.</Helper
											>
										</div>
										<button
											type="button"
											class="pb-1 text-xs text-blue-800 hover:underline disabled:cursor-not-allowed disabled:text-gray-400 disabled:no-underline"
											disabled={preventEdits ||
												slideGenerationPrompt === lectureSlideDefaultGenerationPrompt}
											onclick={() => {
												slideGenerationPrompt = lectureSlideDefaultGenerationPrompt;
											}}>Reset to default</button
										>
									</div>
									<Textarea
										id="slide_generation_prompt"
										name="slide_generation_prompt"
										rows={6}
										bind:value={slideGenerationPrompt}
										disabled={preventEdits}
										class="text-sm"
									/>
								</div>
								<div class="col-span-2 mb-1">
									<div class="flex items-end justify-between gap-3">
										<div>
											<div class="flex items-center gap-2">
												<Label for="slide_narration_prompt" class="mb-0 text-gray-800">
													<div class="flex flex-row gap-1">
														<div>Narration Instructions</div>

														{#if slideNarrationPromptEditedFromDefault}
															<div>&middot;</div>
															<div class="text-gray-500">Edited from default</div>
														{/if}
													</div>
												</Label>
											</div>
											<Helper class="pb-1"
												>Used to generate narration from each slide and author notes.</Helper
											>
										</div>
										<button
											type="button"
											class="pb-1 text-xs text-blue-800 hover:underline disabled:cursor-not-allowed disabled:text-gray-400 disabled:no-underline"
											disabled={preventEdits ||
												slideNarrationPrompt === lectureSlideDefaultNarrationPrompt}
											onclick={() => {
												slideNarrationPrompt = lectureSlideDefaultNarrationPrompt;
											}}>Reset to default</button
										>
									</div>
									<Textarea
										id="slide_narration_prompt"
										name="slide_narration_prompt"
										rows={6}
										bind:value={slideNarrationPrompt}
										disabled={preventEdits}
										class="text-sm"
									/>
								</div>
								{#if hasSetLectureSlideContentJson && lectureSlidePageDrafts.length > 0}
									<div class="col-span-2 mb-1">
										<Label for="lecture_slide_content_json" class="mb-0 text-gray-800">
											Lecture Content JSON
										</Label>
										<Helper class="pb-1">
											Edit all slide notes, narration, and end-of-slide questions in one document.
											The source_context fields are reference-only; slide timing is derived
											automatically. In spoken fields, use
											<span class="font-mono">{LECTURE_PRONUNCIATION_EXAMPLE}</span> to display “lead”
											and pronounce it “leed.” Words or phrases are supported on either side of the arrow.
										</Helper>
										<Textarea
											id="lecture_slide_content_json"
											name="lecture_slide_content_json"
											rows={18}
											bind:value={lectureSlideContentJson}
											disabled={preventEdits}
											onfocus={() => {
												lectureSlideContentJsonEditing = true;
											}}
											oninput={validateLectureSlideContentJsonDraft}
											onblur={finishEditingLectureSlideContentJson}
											class="font-mono text-xs"
										/>
										{#if lectureSlideContentJsonError}
											<Helper class="pt-1 text-red-700">{lectureSlideContentJsonError}</Helper>
										{/if}
									</div>
								{/if}
								{#if !data.isCreating}
									<div class="mb-2 flex flex-col gap-2 text-sm text-gray-600">
										<div class="flex flex-wrap items-center gap-3">
											<button
												type="button"
												class={`${lectureSlideAudioRegenerateButtonPressed ? 'border-blue-300 bg-blue-100 font-semibold text-blue-800 shadow-inner shadow-blue-200' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'} inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-70`}
												disabled={preventEdits ||
													lectureSlideAudioTriggeredByFormChanges ||
													lectureSlideNarrationTriggeredByFormChanges}
												aria-pressed={lectureSlideAudioRegenerateButtonPressed}
												onclick={() => {
													regenerateSlideAudioRequested = !regenerateSlideAudioRequested;
												}}
											>
												<RefreshOutline class="h-3 w-3" />
												<span>Regenerate audio</span>
											</button>
											<span class="text-xs text-gray-600"
												>Re-creates narration audio from the current narration text.</span
											>
										</div>
										<div class="flex flex-wrap items-center gap-3">
											<button
												type="button"
												class={`${lectureSlideNarrationRegenerateButtonPressed ? 'border-blue-300 bg-blue-100 font-semibold text-blue-800 shadow-inner shadow-blue-200' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'} inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-70`}
												disabled={preventEdits || lectureSlideNarrationTriggeredByFormChanges}
												aria-pressed={lectureSlideNarrationRegenerateButtonPressed}
												onclick={() => {
													regenerateSlideNarrationRequested = !regenerateSlideNarrationRequested;
												}}
											>
												<RefreshOutline class="h-3 w-3" />
												<span>Regenerate narration</span>
											</button>
											<span class="text-xs text-gray-600"
												>Re-runs slide narration text generation and then audio.</span
											>
										</div>
										<div class="flex flex-wrap items-center gap-3">
											<button
												type="button"
												class={`${lectureSlideQuestionsRegenerateButtonPressed ? 'border-blue-300 bg-blue-100 font-semibold text-blue-800 shadow-inner shadow-blue-200' : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'} inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-70`}
												disabled={preventEdits || lectureSlideQuestionsTriggeredByFormChanges}
												aria-pressed={lectureSlideQuestionsRegenerateButtonPressed}
												onclick={() => {
													regenerateSlideQuestionsRequested = !regenerateSlideQuestionsRequested;
												}}
											>
												<RefreshOutline class="h-3 w-3" />
												<span>Regenerate questions</span>
											</button>
											<span class="text-xs text-gray-600"
												>Re-runs generated knowledge checks for the slides.</span
											>
										</div>
									</div>
								{/if}
							{/if}

							<div class="col-span-2 mb-1 space-y-4">
								{#if isLectureSlideMode}
									<ElevenLabsProfileSettings
										id="elevenlabs-narration"
										title="Slide narration, translations, and knowledge checks"
										description="Used for original slide narration, every translated narration track, and spoken knowledge checks. The selected model determines which translation languages are available."
										bind:profile={narrationProfile}
										disabled={preventEdits}
										previewing={validatingVoiceComponent === 'narration'}
										previewDisabled={validatingVoiceId || voiceId.trim().length === 0}
										sampleText={currentComponentVoiceSample(
											componentVoiceSamples.narration,
											narrationProfile
										).text}
										sampleAudioSrc={currentComponentVoiceSample(
											componentVoiceSamples.narration,
											narrationProfile
										).audioSrc}
										previewError={currentComponentVoiceSample(
											componentVoiceSamples.narration,
											narrationProfile
										).error}
										onPreview={() => validateLectureVideoVoice('narration')}
									/>
								{:else}
									<ElevenLabsProfileSettings
										id="elevenlabs-knowledge-check"
										title="Knowledge checks"
										description="Used for spoken question introductions and answer feedback."
										bind:profile={knowledgeCheckProfile}
										disabled={preventEdits}
										previewing={validatingVoiceComponent === 'knowledge_check'}
										previewDisabled={validatingVoiceId || voiceId.trim().length === 0}
										sampleText={currentComponentVoiceSample(
											componentVoiceSamples.knowledge_check,
											knowledgeCheckProfile
										).text}
										sampleAudioSrc={currentComponentVoiceSample(
											componentVoiceSamples.knowledge_check,
											knowledgeCheckProfile
										).audioSrc}
										previewError={currentComponentVoiceSample(
											componentVoiceSamples.knowledge_check,
											knowledgeCheckProfile
										).error}
										onPreview={() => validateLectureVideoVoice('knowledge_check')}
									/>
								{/if}
								<ElevenLabsProfileSettings
									id="elevenlabs-live-chat"
									title="Spoken live chat"
									description="Used when the assistant speaks an answer during lesson chat."
									bind:profile={liveChatProfile}
									disabled={preventEdits}
									previewing={validatingVoiceComponent === 'live_chat'}
									previewDisabled={validatingVoiceId || voiceId.trim().length === 0}
									sampleText={currentComponentVoiceSample(
										componentVoiceSamples.live_chat,
										liveChatProfile
									).text}
									sampleAudioSrc={currentComponentVoiceSample(
										componentVoiceSamples.live_chat,
										liveChatProfile
									).audioSrc}
									previewError={currentComponentVoiceSample(
										componentVoiceSamples.live_chat,
										liveChatProfile
									).error}
									onPreview={() => validateLectureVideoVoice('live_chat')}
								/>
							</div>

							<hr />
						{/if}

						<div class="col-span-2 mb-1">
							<Checkbox
								id="should_record_user_information"
								name="should_record_user_information"
								disabled={preventEdits || isClassPrivate}
								bind:checked={shouldRecordNameOrVoice}
								><div class="flex flex-row gap-1">
									<div>
										{#if interactionMode === 'voice'}Record User Name and Conversation{/if}
										{#if interactionMode !== 'voice'}Record User Name{/if}
									</div>
									{#if isClassPrivate}<div>&middot;</div>
										<div>Unavailable for Private Groups</div>{/if}
								</div></Checkbox
							>
							<Helper
								>{#if interactionMode !== 'voice'}Control whether moderators should be able to view
									the user's name when viewing a thread. When checked, users will be given a notice
									that their name will be visible to moderators. Published threads will display
									pseudonyms to members. Only threads <span class="font-extrabold"
										>created while this option is enabled</span
									> will show the user's name.{:else}Control whether moderators should be able to
									view the user's name and listen to a recording of their conversation when viewing
									a thread. When checked, users will be given a notice that their name will be
									visible to moderators and that their conversation will be recorded. Published
									threads will still display pseudonyms to members. Members cannot listen to
									recordings of published threads. Only threads <span class="font-extrabold"
										>created while this option is enabled</span
									> will show the user's name and be recorded.
								{/if}</Helper
							>
						</div>
						<div class="col-span-2 mb-1">
							<Checkbox
								id="prevent_user_thread_deletion"
								name="prevent_user_thread_deletion"
								disabled={preventEdits || isClassPrivate || !shouldRecordNameOrVoice}
								class={isClassPrivate || !shouldRecordNameOrVoice
									? 'text-gray-400 contrast-50 grayscale'
									: 'text-gray-800 contrast-100 grayscale-0'}
								bind:checked={preventUserThreadDeletion}
								>Prevent Users from Deleting Conversations</Checkbox
							>
							<Helper
								>Prevent participants from deleting conversations created with this assistant.
								Moderators can still delete them. Only threads <span class="font-extrabold"
									>created while this option is enabled</span
								> are protected. Recording user information must also be enabled.</Helper
							>
						</div>
						{#if isLectureMode}
							<div class="col-span-2 mb-1">
								<Checkbox
									id="input_moderation_enabled"
									name="input_moderation_enabled"
									disabled={preventEdits}
									bind:checked={inputMonitoringEnabled}
								>
									<div class="flex flex-row items-center gap-1.5">
										<div>Enable Input Monitoring</div>
										<DropdownBadge
											extraClasses="border-amber-400 from-amber-100 to-amber-200 text-amber-800 py-0 px-1"
										>
											<span slot="name">Experimental</span>
										</DropdownBadge>
									</div>
								</Checkbox>
								<Helper>
									Review user text before generating replies. If a message is flagged, the
									conversation becomes read-only.
								</Helper>
							</div>
							<div class="col-span-2 mb-1">
								<Checkbox
									id="allow_lesson_timeline_bypass"
									name="allow_lesson_timeline_bypass"
									disabled={preventEdits}
									bind:checked={allowLessonTimelineBypass}>Allow Timeline Bypass</Checkbox
								>
								<Helper
									>Allow participants to seek ahead in the lesson timeline. When enabled,
									participants can skip ahead to any point in the lesson timeline, skipping any
									knowledge checks in between. Changing this setting will affect existing and future
									lesson sessions.{#if allowLessonTimelineBypass}&nbsp;If you disable this setting,
										participants will no longer be able to seek ahead in existing lesson sessions.{:else}&nbsp;If
										you enable this setting, participants will be able to seek ahead in existing
										lesson sessions.{/if}</Helper
								>
							</div>
							<hr />
						{:else}
							<div class="col-span-2 mb-1">
								<Checkbox
									id="assistant_should_message_first"
									name="assistant_should_message_first"
									disabled={preventEdits}
									bind:checked={assistantShouldMessageFirst}
									>Assistant Should Message First</Checkbox
								>
								<Helper
									>Control whether the assistant should initiate the conversation. When checked,
									users will be able to send their first message after the assistant responds.</Helper
								>
							</div>
							<hr />

							{#if interactionMode === 'voice'}
								<div class="col-span-2 mb-1 flex items-start justify-between gap-6">
									<div class="min-w-0">
										<Label for="realtime_voice">Voice</Label>
										<Helper class="pb-1"
											>Select the voice used when generating audio. For the best quality, choose
											Marin or Cedar.</Helper
										>
										<audio
											controls
											preload="none"
											src={realtimeVoicePreviewUrl(realtimeVoiceValue)}
											class="mt-2 w-full max-w-md"
										></audio>
									</div>
									<select
										id="realtime_voice"
										name="realtime_voice"
										class="block w-52 shrink-0 rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 focus:border-blue-500 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
										bind:value={realtimeVoiceValue}
										disabled={preventEdits}
									>
										{#each realtimeVoiceOptions as option (option.value)}
											<option value={option.value}>{option.label}</option>
										{/each}
									</select>
								</div>

								<div class="col-span-2 mb-1">
									<div class="flex items-start justify-between gap-6">
										<div>
											<Label for="realtime_speed">Voice speed</Label>
											<Helper class="pb-1"
												>The speed of the model's spoken response as a multiple of the original
												speed. 1.0 is the default speed. 0.25 is the minimum speed. 1.5 is the
												maximum speed. It's also possible to prompt the model to speak faster or
												slower.</Helper
											>
										</div>
										<Badge
											class="flex shrink-0 flex-row items-center gap-x-2 rounded-md border border-sky-400 bg-gradient-to-b from-sky-100 to-sky-200 px-2 py-0.5 text-xs text-sky-800 normal-case"
										>
											<div>{realtimeSpeedValue.toFixed(2)}x</div>
										</Badge>
									</div>
									<Range
										id="realtime_speed"
										name="realtime_speed"
										min="0.25"
										max="1.5"
										step="0.05"
										bind:value={realtimeSpeedValue}
										disabled={preventEdits}
										class="appearance-auto"
									/>
								</div>

								<div class="col-span-2 mb-1 flex items-start justify-between gap-6">
									<div>
										<Label for="realtime_noise_reduction">Microphone noise reduction</Label>
										<Helper class="pb-1"
											>Noise reduction applied to audio input. Near field is for close-talking
											microphones such as headphones. Far field is for far-field microphones such as
											laptop or conference room microphones.
										</Helper>
									</div>
									<select
										id="realtime_noise_reduction"
										name="realtime_noise_reduction"
										class="block w-40 shrink-0 rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 focus:border-blue-500 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
										bind:value={realtimeNoiseReductionValue}
										disabled={preventEdits}
									>
										{#each realtimeNoiseReductionOptions as option (option.value)}
											<option value={option.value}>{option.label}</option>
										{/each}
									</select>
								</div>

								<div class="col-span-2 mb-1 flex items-start justify-between gap-6">
									<div>
										<Label for="realtime_transcription_model">Transcription Model</Label>
										<Helper class="pb-1"
											>Whisper 1 keeps the existing transcription behavior. GPT Realtime Whisper
											uses OpenAI's newer realtime transcription model for stronger transcription
											quality.</Helper
										>
									</div>
									<select
										id="realtime_transcription_model"
										name="realtime_transcription_model"
										class="block w-56 shrink-0 rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 focus:border-blue-500 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
										bind:value={realtimeTranscriptionModelValue}
										disabled={preventEdits}
									>
										{#each realtimeTranscriptionModelOptions as option (option.value)}
											<option value={option.value}>{option.label}</option>
										{/each}
									</select>
								</div>

								<div class="col-span-2 mb-1 flex items-start justify-between gap-6">
									<div>
										<Label for="realtime_vad_mode">Automatic turn detection</Label>
										<Helper class="pb-1"
											>Choose how voice mode decides the user has finished speaking. <br /><br
											/>Normal means that the model will detect the start and end of speech based on
											audio volume and respond at the end of user speech. <br /><br />Semantic uses
											a turn detection model (in conjunction with VAD) to semantically estimate
											whether the user has finished speaking, then dynamically sets a timeout based
											on this probability. For example, if user audio trails off with “uhhm”, the
											model will score a low probability of turn end and wait longer for the user to
											continue speaking. This can be useful for more natural conversations, but may
											have a higher latency.</Helper
										>
									</div>
									<ButtonGroup class="shrink-0">
										{#each realtimeVadModeOptions as option (option.value)}
											<RadioButton
												value={option.value}
												bind:group={realtimeVadModeValue}
												disabled={preventEdits}
												class={`${preventEdits ? 'hover:bg-transparent' : ''} ${realtimeVadModeValue === option.value ? '!border-blue-300 !bg-blue-100 font-semibold !text-blue-800 !shadow-blue-200' : ''} select-none`}
												>{option.label}</RadioButton
											>
										{/each}
									</ButtonGroup>
								</div>

								{#if realtimeVadModeValue === 'semantic_vad'}
									<div
										class="col-span-2 mb-1 flex items-start justify-between gap-6 overflow-hidden"
										transition:slide={{ duration: 180 }}
									>
										<div>
											<Label for="realtime_eagerness">Realtime eagerness</Label>
											<Helper class="pb-1"
												>Adjust how quickly or patiently the model waits to respond. Higher
												eagerness means faster responses. Auto is equivalent to medium. Low waits up
												to 8 seconds, medium waits up to 4 seconds, and high waits up to 2 seconds.</Helper
											>
										</div>
										<select
											id="realtime_eagerness"
											name="realtime_eagerness"
											class="block w-40 shrink-0 rounded-lg border border-gray-300 bg-gray-50 p-2.5 text-sm text-gray-900 focus:border-blue-500 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
											bind:value={realtimeEagernessValue}
											disabled={preventEdits}
										>
											{#each realtimeEagernessOptions as option (option.value)}
												<option value={option.value}>{option.label}</option>
											{/each}
										</select>
									</div>
								{:else}
									<div
										class="col-span-2 mb-1 grid grid-cols-2 gap-4 overflow-hidden"
										transition:slide={{ duration: 180 }}
									>
										<div>
											<Label for="realtime_vad_threshold">Activation threshold</Label>
											<Helper class="pb-1"
												>A higher threshold will require louder audio to activate the model, and
												thus might perform better in noisy environments.</Helper
											>
											<Input
												id="realtime_vad_threshold"
												name="realtime_vad_threshold"
												type="number"
												min="0"
												max="1"
												step="0.05"
												bind:value={realtimeVadThresholdValue}
												disabled={preventEdits}
											/>
										</div>
										<div>
											<Label for="realtime_vad_prefix_padding_ms">Prefix padding</Label>
											<Helper class="pb-1"
												>Amount of audio to include before the turn detections marks as the point
												where the user has started speaking, in seconds.</Helper
											>
											<Input
												id="realtime_vad_prefix_padding_ms"
												name="realtime_vad_prefix_padding_ms"
												type="number"
												min="0"
												step="any"
												value={realtimeVadPrefixPaddingSecondsValue}
												disabled={preventEdits}
												oninput={(event) => {
													realtimeVadPrefixPaddingSecondsValue = Number(
														(event.currentTarget as HTMLInputElement).value
													);
												}}
											/>
										</div>
										<div>
											<Label for="realtime_vad_silence_duration_ms">Silence duration</Label>
											<Helper class="pb-1"
												>Duration of silence to detect speech stop, in seconds. With shorter values
												the model will respond more quickly, but may jump in on short pauses from
												the user.</Helper
											>
											<Input
												id="realtime_vad_silence_duration_ms"
												name="realtime_vad_silence_duration_ms"
												type="number"
												min="0"
												step="any"
												value={realtimeVadSilenceDurationSecondsValue}
												disabled={preventEdits}
												oninput={(event) => {
													realtimeVadSilenceDurationSecondsValue = Number(
														(event.currentTarget as HTMLInputElement).value
													);
												}}
											/>
										</div>
										<div>
											<Label for="realtime_vad_idle_timeout_ms">Idle timeout</Label>
											<Helper class="pb-1"
												>Optional timeout after which a model response will be triggered
												automatically. This is useful for situations in which a long pause from the
												user is unexpected. The model will effectively prompt the user to continue
												the conversation based on the current context. Use 5 to 30 seconds.</Helper
											>
											<Input
												id="realtime_vad_idle_timeout_ms"
												name="realtime_vad_idle_timeout_ms"
												type="number"
												min="5"
												max="30"
												step="any"
												value={realtimeVadIdleTimeoutSecondsValue ?? ''}
												disabled={preventEdits}
												oninput={(event) => {
													const value = (event.currentTarget as HTMLInputElement).value;
													realtimeVadIdleTimeoutSecondsValue =
														normalizeRealtimeVadIdleTimeoutSeconds(value);
												}}
											/>
										</div>
									</div>
								{/if}
								<hr />
							{/if}
						{/if}

						{#if supportsTemperatureForCurrentReasoning}
							<div class="flex flex-col">
								<Label for="temperature">Temperature</Label>
								{#if interactionMode === 'voice'}
									<Helper class="pb-1"
										>Select the model's "temperature," a setting from 0.6 to 1.2 that controls how
										creative or predictable the assistant's responses are. For audio models, a
										temperature of 0.8 is highly recommended for best performance. You can change
										this setting anytime.</Helper
									>
								{:else}
									<Helper class="pb-1"
										>Select the model's "temperature," a setting from 0 to 2 that controls how
										creative or predictable the assistant's responses are. For reliable, focused
										answers, choose a temperature closer to 0.2. For more varied or creative
										responses, try a setting closer to 1. Avoid setting the temperature much above 1
										unless you need very experimental responses, as it may lead to less predictable
										and more random answers.</Helper
									>
								{/if}
							</div>
							<div class="mt-2 flex flex-row justify-between">
								<div class="flex flex-row items-center gap-1 text-sm">
									<ArrowLeftOutline />
									<div>More focused</div>
								</div>
								<Badge
									class="flex shrink-0 flex-row items-center gap-x-2 rounded-md border border-sky-400 bg-gradient-to-b from-sky-100 to-sky-200 px-2 py-0.5 text-xs text-sky-800 normal-case"
								>
									<div>Temperature: {temperatureValue.toFixed(1)}</div>
								</Badge>
								<div class="flex flex-row items-center gap-1 text-sm">
									<div>More creative</div>
									<ArrowRightOutline />
								</div>
							</div>
							{#if interactionMode !== 'voice'}
								<Range
									id="temperature"
									name="temperature"
									min={minChatTemperature}
									max={maxChatTemperature}
									bind:value={temperatureValue}
									step="0.1"
									disabled={preventEdits}
									onchange={checkForLargeTemperatureChat}
									class="appearance-auto"
								/>
								<div class="mx-2 grid grid-cols-20 gap-0">
									<button
										type="button"
										class="col-span-4 ml-1 flex flex-col items-center justify-start border-0 bg-transparent"
										onclick={() => {
											temperatureValue = defaultChatTemperature;
											_temperatureValue = defaultChatTemperature;
										}}
										onkeydown={(e) => {
											if (e.key === 'Enter' || e.key === ' ') {
												temperatureValue = defaultChatTemperature;
												_temperatureValue = defaultChatTemperature;
											}
										}}
									>
										<HeartSolid class="max-w-fit text-gray-500" />
										<div class="mx-10 mt-1 text-center text-sm text-wrap">
											Default (recommended)
										</div>
									</button>
									<button
										type="button"
										class="col-span-4 col-start-6 flex flex-col items-center justify-start border-0 bg-transparent"
										onclick={() => {
											temperatureValue = 0.7;
											_temperatureValue = 0.7;
										}}
										onkeydown={(e) => {
											if (e.key === 'Enter' || e.key === ' ') {
												temperatureValue = 0.7;
												_temperatureValue = 0.7;
											}
										}}
									>
										<LightbulbSolid class="max-w-fit text-gray-500" />
										<div class="mx-10 mt-1 text-center text-sm text-wrap">
											Great for creative tasks and brainstorming
										</div>
									</button>
									<div
										class="col-span-9 col-start-12 -mr-2 -ml-2 h-6 h-fit rounded-md border border-amber-400 bg-gradient-to-b from-amber-100 to-amber-200 py-1 text-center text-sm text-amber-800"
									>
										Output may be unpredictable
									</div>
								</div>
							{:else}
								<Range
									id="temperature"
									name="temperature"
									min={minAudioTemperature}
									max={maxAudioTemperature}
									bind:value={temperatureValue}
									step="0.1"
									disabled={preventEdits}
									onchange={checkForLargeTemperatureAudio}
									class="appearance-auto"
								/>
								<div class="mx-2 grid grid-cols-6 gap-0">
									<button
										type="button"
										class="col-span-4 ml-1 flex flex-col items-center justify-start border-0 bg-transparent"
										onclick={() => {
											temperatureValue = defaultAudioTemperature;
											_temperatureValue = defaultAudioTemperature;
										}}
										onkeydown={(e) => {
											if (e.key === 'Enter' || e.key === ' ') {
												temperatureValue = defaultAudioTemperature;
												_temperatureValue = defaultAudioTemperature;
											}
										}}
									>
										<HeartSolid class="max-w-fit text-gray-500" />
										<div class="mx-10 mt-1 text-center text-sm text-wrap">
											Default (highly recommended)
										</div>
									</button>
								</div>
							{/if}
						{/if}
						{#if supportsVerbosity}
							<div class="flex flex-col">
								<Label for="verbosity">Verbosity</Label>
								<Helper class="pb-1"
									>Select your desired verbosity. Verbosity determines how many output tokens are
									generated. Lowering the number of tokens reduces overall latency. While the
									model's reasoning approach stays mostly the same, the model finds ways to answer
									more concisely—which can either improve or diminish answer quality, depending on
									your use case. Here are some scenarios for both ends of the verbosity spectrum:
									<ol class="ml-7 list-disc">
										<li class="my-1">
											<span class="font-medium">High verbosity:</span> Use when you need the model to
											provide thorough explanations of documents or perform extensive code refactoring.
										</li>
										<li class="my-1">
											<span class="font-medium">Low verbosity:</span> Best for situations where you want
											concise answers or simple code generation, such as SQL queries.
										</li>
									</ol>
									Models before GPT-5 have used medium verbosity by default. With GPT-5, this option is
									configurable as one of&nbsp;<span class="font-mono">high</span>,
									<span class="font-mono">medium</span>, or <span class="font-mono">low</span>. When
									generating code, <span class="font-mono">medium</span> and
									<span class="font-mono">high</span>
									verbosity levels yield longer, more structured code with inline explanations, while
									<span class="font-mono">low</span>
									verbosity produces shorter, more concise code with minimal commentary. The default value
									is
									<span class="font-mono">low</span>.</Helper
								>
							</div>
							<Range
								id="verbosity"
								name="verbosity"
								min="0"
								max="2"
								bind:value={verbosityValue}
								step="1"
								disabled={preventEdits}
								class="appearance-auto"
							/>
							<div class="mt-2 flex flex-row justify-between">
								<p class="text-sm">low</p>
								<p class="text-sm">medium</p>
								<p class="text-sm">high</p>
							</div>
						{/if}
						{#if !isLectureMode}
							<hr />
							<div class="col-span-2 mb-1">
								<Checkbox
									id="allow_user_file_uploads"
									name="allow_user_file_uploads"
									disabled={preventEdits}
									bind:checked={allowUserFileUploads}
								>
									<div class="flex flex-row gap-1"><div>Allow Users to Upload Files</div></div>
								</Checkbox>

								<Helper>
									Control whether users can upload their own files when interacting with this
									assistant. When unchecked, users will not be able to attach their own files to
									messages, even if the assistant has file search or code interpreter enabled. Files
									that you add to the assistant will still be available for the assistant to use. <b
										>This setting will only apply when you enable File Search or Code Interpreter in
										Chat Mode models.</b
									></Helper
								>
							</div>

							<div class="col-span-2 mb-1">
								<Checkbox
									id="allow_user_image_uploads"
									name="allow_user_image_uploads"
									disabled={preventEdits}
									bind:checked={allowUserImageUploads}
								>
									<div class="flex flex-row gap-1"><div>Allow Users to Upload Images</div></div>
								</Checkbox>

								<Helper>
									Control whether users can upload their own images when interacting with this
									assistant. When unchecked, users will not be able to attach their own images to
									messages, even if the assistant's model has Vision capabilities. <b
										>This setting will only apply to Chat Mode models with Vision capabilities{effectiveVisionSupportOverride ===
										false
											? ', or when you enable Vision capabilities through Image Descriptions.'
											: '.'}</b
									></Helper
								>
							</div>
							<hr />

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_file_search_queries"
									name="hide_file_search_queries"
									disabled={preventEdits}
									bind:checked={hideFileSearchQueries}
								>
									<div class="flex flex-row gap-1">
										<div>Hide File Search Queries from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see the queries the assistant uses for file searches.
									Depending on your prompt, these queries may contain sensitive information or
									provide information about how you have designed the assistant. When checked,
									members will not see the queries. Moderators can always review file search
									queries. <b
										>This setting will only apply to Chat Mode models with File Search enabled.</b
									></Helper
								>
							</div>

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_file_search_result_quotes"
									name="hide_file_search_result_quotes"
									class={hideFileSearchDocumentNames
										? 'text-gray-400 contrast-50 grayscale'
										: 'text-gray-800 contrast-100 grayscale-0'}
									disabled={preventEdits || hideFileSearchDocumentNames}
									bind:checked={hideFileSearchResultQuotes}
								>
									<div class="flex flex-row gap-1">
										<div>Hide File Search Result Quotes from Members</div>

										{#if hideFileSearchDocumentNames}
											<div>&middot;</div>
											<div>"Completely Hide File Search Results" selected</div>
										{/if}
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see the text the assistant retrieves from each file
									during File Search. Depending on the materials you make available to the
									assistant, quotes may contain sensitive information like answer keys. When
									checked, members will not see the document quotes returned during file searches.
									Moderators can always review file search results. <b
										>This setting will only apply to Chat Mode models with File Search enabled.</b
									></Helper
								>
							</div>
							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_file_search_document_names"
									name="hide_file_search_document_names"
									disabled={preventEdits}
									bind:checked={hideFileSearchDocumentNames}
								>
									<div class="flex flex-row gap-1">
										<div>Completely Hide File Search Results from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Hide the names of the documents the assistant retrieves in file searches from
									members, on top of quotes. In some cases, document names may contain sensitive
									information. When checked, PingPong will completely hide file search results.
									Moderators can always review file search results. <b
										>This setting will only apply to Chat Mode models with File Search enabled.</b
									></Helper
								>
							</div>

							<hr />
							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_code_interpreter_code"
									name="hide_code_interpreter_code"
									disabled={preventEdits}
									bind:checked={hideCodeInterpreterCode}
								>
									<div class="flex flex-row gap-1">
										<div>Hide Code Interpreter Code from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see the code the assistant runs in Code Interpreter.
									Depending on your prompt, this code may reveal answers, solution logic, or
									assessment details. When checked, members will not see Code Interpreter code.
									Moderators can always review Code Interpreter code. <b
										>This setting will only apply to Chat Mode models with Code Interpreter enabled.</b
									></Helper
								>
							</div>

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_code_interpreter_output"
									name="hide_code_interpreter_output"
									disabled={preventEdits}
									bind:checked={hideCodeInterpreterOutput}
								>
									<div class="flex flex-row gap-1">
										<div>Hide Code Interpreter Output from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see output logs and generated images returned by Code
									Interpreter. In some cases, this output may contain answers or verification
									details for practice and quiz problems. When checked, members will not see Code
									Interpreter output. However, note that assistants may still refer to the output in
									their responses. Moderators can always review Code Interpreter output. <b
										>This setting will only apply to Chat Mode models with Code Interpreter enabled.</b
									></Helper
								>
							</div>

							<div class="col-span-2 mb-1">
								<div
									class="rounded-lg border border-blue-400 bg-gradient-to-b from-blue-50 to-blue-100 p-3 text-blue-800"
								>
									<div class="flex flex-row items-center gap-x-3">
										<LightbulbSolid size="md" class="shrink-0" />
										<div class="flex flex-col text-xs">
											<span class="font-bold"
												>Assistant responses may show and allow members to download files and images
												generated with Code Interpreter</span
											>
											<span
												>When Code Interpreter is enabled, the assistant may show and allow members
												to download files and images generated with Code Interpreter. Images
												generated with Code Interpreter may also appear in assistant messages. You
												may be able to control this behavior in your assistant's instructions.</span
											>
										</div>
									</div>
								</div>
							</div>

							<hr />
							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_web_search_sources"
									name="hide_web_search_sources"
									disabled={preventEdits || hideWebSearchActions}
									class={hideWebSearchActions
										? 'text-gray-400 contrast-50 grayscale'
										: 'text-gray-800 contrast-100 grayscale-0'}
									bind:checked={hideWebSearchSources}
								>
									<div class="flex flex-row gap-1">
										<div>Hide Web Search Sources from Members</div>

										{#if hideWebSearchActions}
											<div>&middot;</div>
											<div>"Completely Hide Web Search Actions" selected</div>
										{/if}
									</div>
								</Checkbox>

								<Helper>
									When the assistant uses web search, it may consider a number of sources before
									drafting its response. Many of the sources are often not used in the final
									response. Control whether members can see all sources. When checked, members will
									not see the sources the assistant used during web searches. Moderators can always
									review web search sources. <b
										>This setting will only apply to Chat Mode models with Web Search enabled.</b
									></Helper
								>
							</div>

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_web_search_actions"
									name="hide_web_search_actions"
									disabled={preventEdits}
									bind:checked={hideWebSearchActions}
								>
									<div class="flex flex-row gap-1">
										<div>Completely Hide Web Search Actions from Members</div>
									</div>
								</Checkbox>

								<Helper>
									When the assistant uses web search, it may perform various actions such as
									querying search engines, clicking on links, and extracting information. This
									setting controls whether members can see these web search actions. When checked,
									members will see that the assistant is searching the web without revealing
									specific actions. Moderators can always review web search actions. <b
										>This setting will only apply to Chat Mode models with Web Search enabled.</b
									></Helper
								>
							</div>
							<div class="col-span-2 mb-1">
								<div
									class="flex flex-row items-center justify-between gap-x-4 rounded-lg border border-blue-400 bg-gradient-to-b from-blue-50 to-blue-100 p-3 text-blue-800"
								>
									<div class="flex flex-row items-center gap-x-3">
										<LightbulbSolid size="md" class="shrink-0" />
										<div class="flex flex-col text-xs">
											<span class="font-bold"
												>Assistant responses may include inline URL citations</span
											>
											<span
												>When the assistant uses web search, URL citations may be included in its
												responses. Citations show the domain inline, and the web address and title
												in a popover. Members can click the inline citation to visit the source. You
												can interact with the example citation on the right.</span
											>
										</div>
									</div>
									<div class="flex flex-row items-center gap-x-3">
										<WebSourceChip
											source={{
												url: 'https://openai.com/index/gpt-5-1/',
												type: 'url',
												title: 'GPT-5.1: A smarter, more conversational ChatGPT'
											}}
											type="chip"
										/>
									</div>
								</div>
							</div>

							<hr />

							<div class="col-span-2 mb-1">
								<Checkbox
									id="disable_prompt_randomization"
									name="disable_prompt_randomization"
									disabled={preventEdits}
									bind:checked={disablePromptRandomization}
								>
									<div class="flex flex-row gap-1"><div>Disable Prompt Randomization</div></div>
								</Checkbox>

								<Helper>
									Leave
									<span class="font-mono">&lt;random&gt;</span>

									blocks in the assistant prompt unprocessed. Use this when the prompt needs to show
									randomization syntax as an example or template instead of executing it.</Helper
								>
							</div>
							<hr />

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_reasoning_summaries"
									name="hide_reasoning_summaries"
									disabled={preventEdits}
									bind:checked={hideReasoningSummaries}
								>
									<div class="flex flex-row gap-1">
										<div>Hide Reasoning Summaries from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see summaries of the assistant's reasoning process. In
									some cases, this material may contain sensitive information or insights about the
									assistant's internal logic or prompt. When checked, members will not see the
									reasoning summaries. Moderators can always review reasoning summaries. <b
										>This setting will only apply to Chat Mode reasoning models.</b
									></Helper
								>
							</div>
							<hr />

							<div class="col-span-2 mb-1">
								<Checkbox
									id="hide_mcp_server_call_details"
									name="hide_mcp_server_call_details"
									disabled={preventEdits}
									bind:checked={hideMCPServerCallDetails}
								>
									<div class="flex flex-row gap-1">
										<div>Hide MCP Server call details from Members</div>
									</div>
								</Checkbox>

								<Helper>
									Control whether members can see MCP Server call details. In some cases, this
									material may contain sensitive information or insights about the assistant's
									internal logic or prompt. When checked, members will see when the assistant makes
									calls to an MCP Server, including which tools are called, but will not see
									detailed payloads or responses. Moderators can always review MCP Server call
									details. <b
										>This setting will only apply to Chat Mode models with the MCP Server tool
										enabled.</b
									></Helper
								>
							</div>
							<hr />
						{/if}

						{#if !data.isCreating || isLectureMode}
							<div class="col-span-2 mb-1">
								<span
									class="block text-sm font-medium text-gray-900 rtl:text-right dark:text-gray-300"
								>
									Assistant Version: {assistantVersion === 3
										? 'Next-Gen Assistants'
										: assistantVersion
											? 'Classic Assistants'
											: 'No Version Information'}
								</span>

								{#if isLectureMode}
									<Helper class="pb-1"
										>Lecture video mode assistants always use Next-Gen Assistants.</Helper
									>
								{:else}
									<Helper class="pb-1"
										>Shows which version of Assistants you’re using. Next-Gen Assistants are the
										next generation of PingPong Assistants. They're designed to enable additional
										capabilities and improve reliability. Most new Assistants you create will
										automatically use this Next-Gen version. Existing Classic Assistants will
										continue to work just as expected and will be upgraded to Next-Gen in the future
										so you can take advantage of the latest improvements.</Helper
									>
								{/if}
								{#if canSwitchAssistantVersion}
									<div class="mt-4 flex flex-row gap-1.5">
										<DropdownBadge
											extraClasses="border-amber-400 from-amber-100 to-amber-200 text-amber-800 py-0 px-1"
											><span slot="name">Preview</span></DropdownBadge
										>
										<div class="text-sm font-medium text-gray-900">
											{#if (assistantVersion === 3 && convertToNextGen === null) || (assistantVersion === 2 && convertToNextGen === false)}
												Revert back to the previous generation of Voice Mode assistants
											{:else}
												Switch to the new generation of Voice Mode assistants
											{/if}
										</div>
									</div>
									<Helper class="mt-1"
										>Help us test the next generation of Voice Mode assistants, designed to enable
										additional capabilities and improve reliability. During the preview period,
										Next-Gen voice assistants may be unstable and result in missing or incomplete
										transcripts. You can switch back to the previous assistant generation at any
										time.</Helper
									>
									<div class="mt-2 flex flex-row items-center gap-2">
										<Button
											type="button"
											size="xs"
											color="light"
											class="w-fit"
											disabled={preventEdits || convertToNextGen !== null}
											onclick={switchAssistantVersion}
											>{convertToNextGen === true
												? 'Converts to Next-Gen on Save'
												: convertToNextGen === false
													? 'Switches to Classic on Save'
													: assistantVersion === 3
														? 'Switch Back to Classic'
														: 'Convert to Next-Gen'}</Button
										>
									</div>
								{/if}
							</div>
							<hr />
						{:else if canSwitchAssistantVersion}
							<div class="col-span-2 mb-1">
								<Checkbox
									id="create_classic_assistant"
									name="create_classic_assistant"
									class={isClassicRequired ? 'text-gray-400 contrast-50 grayscale' : ''}
									disabled={preventEdits || isClassicRequired}
									checked={createClassicAssistant}
									onchange={() => {
										createClassicAssistantByProviderOrUser =
											!createClassicAssistantByProviderOrUser;
									}}
									><div class="flex flex-wrap gap-1">
										<div>Create Classic Assistant</div>
										{#if data?.enforceClassicAssistants}
											<div>&middot;</div>
											<div>Next-Gen Assistants unavailable for your AI Provider</div>
										{/if}

										{#if interactionMode === 'voice' && enforceClassicAssistantsForVoice}
											<div>&middot;</div>
											<div>Voice Mode requires Classic Assistants</div>
										{/if}
									</div>
								</Checkbox>

								<Helper>
									Control whether to use the previous generation of Assistants. When checked, you'll
									create a Classic Assistant instead of a Next-Gen Assistant.<br /><br />Next-Gen
									Assistants are the next generation of PingPong Assistants. They're designed to
									enable additional capabilities and improve reliability. Most new Assistants you
									create will automatically use this Next-Gen version. Existing Classic Assistants
									will continue to work just as expected and will be upgraded to Next-Gen in the
									future so you can take advantage of the latest improvements.</Helper
								>
							</div>

							<hr />
						{/if}

						<div class="col-span-2 mb-1">
							<Label for="notes">Notes</Label>
							<Helper class="pb-1"
								>Add any notes here. This information is <strong>not</strong> shown to users, and intended
								for documentation.</Helper
							>
							<Textarea
								id="notes"
								name="notes"
								class="field-sizing-content min-h-32"
								bind:value={notes}
								disabled={preventEdits}
							/>
						</div>
					</div>
				</AccordionItem>
			</Accordion>
		</div>

		<input type="hidden" name="assistantId" value={assistant?.id} />

		<div class="col-span-2 mt-4 flex items-center border-t pt-4">
			<span id="assistant-save-button" class="inline-block">
				<Button
					pill
					class={`border border-orange bg-orange text-white hover:bg-orange-dark ${selectedModelUnavailable ? 'pointer-events-none' : ''}`}
					type="submit"
					disabled={selectedModelUnavailable ||
						$loading ||
						uploadingFSPrivate ||
						uploadingCIPrivate ||
						uploadingLectureVideo ||
						uploadingLectureSlides ||
						uploadingLectureSlideContext}>{saveButtonLabel}</Button
				>
			</span>
			{#if selectedModelUnavailable}
				<Tooltip triggeredBy="#assistant-save-button" placement="top" arrow={false}>
					Select an available model before saving the assistant.
				</Tooltip>
			{/if}
			<Button
				disabled={$loading ||
					uploadingFSPrivate ||
					uploadingCIPrivate ||
					uploadingLectureVideo ||
					uploadingLectureSlides ||
					uploadingLectureSlideContext}
				href={`/group/${data.class.id}/assistant`}
				color="red"
				pill
				class="ml-4 rounded-full border border-blue-dark-40 bg-blue-light-50 text-blue-dark-50 hover:bg-blue-light-40"
				>Cancel</Button
			>
		</div>
	</form>
</div>
