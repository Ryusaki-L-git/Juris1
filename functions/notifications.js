"use strict";

const NOTIFICATION_TYPES = Object.freeze([
	"quotation_sent",
	"quotation_accepted",
	"quotation_rejected",
	"ticket_reply",
	"ticket_status_changed",
	"account_suspended",
	"account_restored",
	"account_banned",
	"system_announcement",
]);

async function sendNotification(db, { recipientUid, type, title, body, metadata, idempotencyKey, actorUid }) {
	if (!recipientUid || typeof recipientUid !== "string") throw new Error("recipientUid required");
	if (NOTIFICATION_TYPES.indexOf(type) === -1) throw new Error("invalid notification type");
	if (!title || typeof title !== "string") throw new Error("title required");
	if (!idempotencyKey || typeof idempotencyKey !== "string") throw new Error("idempotencyKey required");

	const ref = db.collection("notifications").doc(idempotencyKey);
	const existing = await ref.get();
	if (existing.exists) {
		return { notificationId: ref.id, created: false };
	}
	await ref.set({
		recipientUid,
		type,
		title,
		body: body || null,
		metadata: metadata || null,
		read: false,
		createdAt: new Date(),
		actorUid: actorUid || "system",
		idempotencyKey,
	});
	return { notificationId: ref.id, created: true };
}

async function listNotifications(db, uid, limit) {
	const snap = await db.collection("notifications").where("recipientUid", "==", uid).orderBy("createdAt", "desc").limit(limit || 50).get();
	return snap.docs.map((d) => ({ id: d.id, ...d.data() }));
}

async function markRead(db, uid, notificationId) {
	const ref = db.collection("notifications").doc(notificationId);
	const snap = await ref.get();
	if (!snap.exists) throw new Error("not found");
	if (snap.data().recipientUid !== uid) throw new Error("permission denied");
	await ref.update({ read: true, readAt: new Date() });
	return { ok: true };
}

module.exports = { NOTIFICATION_TYPES, sendNotification, listNotifications, markRead };
