import type { Content } from '#lib/api.ts';
import type { Message } from '#lib/stores/thread.ts';

export function lectureChatContent(content: Content[]): Content[] {
	return content.filter((item) => item.type !== 'web_search_call' && item.type !== 'reasoning');
}

export function hasLectureChatContent(message: Message): boolean {
	return lectureChatContent(message.data.content).some((item) =>
		item.type === 'text' ? item.text.value.trim().length > 0 : true
	);
}

export function lectureChatMessages(messages: Message[], busy: boolean): Message[] {
	return messages.filter(
		(message, index) =>
			message.data.role !== 'assistant' ||
			hasLectureChatContent(message) ||
			(busy && index === messages.length - 1)
	);
}
