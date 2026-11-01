import 'package:cloud_functions/cloud_functions.dart';

class NotificationService {
  NotificationService._();
  static final NotificationService instance = NotificationService._();

  Future<List<Map<String, dynamic>>> listMyNotifications() async {
    final result = await FirebaseFunctions.instance.httpsCallable('listMyNotifications').call();
    final data = result.data as Map;
    return (data['notifications'] as List).cast<Map<String, dynamic>>();
  }

  Future<void> markRead(String notificationId) async {
    await FirebaseFunctions.instance.httpsCallable('markNotificationRead').call({'notificationId': notificationId});
  }
}
