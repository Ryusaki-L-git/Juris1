"use strict";

// Pure restriction-state logic (testable without Firestore).
function isExpiredSuspension(restriction, now) {
	if (!restriction || restriction.type !== "suspension") return false;
	if (!restriction.expiresAt) return false;
	const expiry = restriction.expiresAt instanceof Date ? restriction.expiresAt : new Date(restriction.expiresAt);
	return expiry.getTime() < (now ? now.getTime() : Date.now());
}

function isPermanentBan(restriction) {
	return !!restriction && restriction.type === "ban";
}

function isActiveRestriction(restriction, now) {
	if (!restriction) return false;
	if (restriction.active === false) return false;
	if (isPermanentBan(restriction)) return true;
	if (isExpiredSuspension(restriction, now)) return false;
	return true;
}

function canExpire(restriction) {
	return !!restriction && restriction.type === "suspension" && !!restriction.expiresAt;
}

module.exports = { isExpiredSuspension, isPermanentBan, isActiveRestriction, canExpire };
