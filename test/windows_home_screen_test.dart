import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_core_platform_interface/test.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:lawyers_e_diary/windows/windows_home_screen.dart';

void main() {
  setUpAll(() async {
    TestWidgetsFlutterBinding.ensureInitialized();
    setupFirebaseCoreMocks();
    await Firebase.initializeApp();
  });

  testWidgets('WindowsHomeScreen shows protected state when no user is signed in', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(1400, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(
      const MaterialApp(
        home: WindowsHomeScreen(),
      ),
    );
    await tester.pump();

    expect(find.text('Your workspace is protected'), findsOneWidget);
    expect(find.text('Sign in to access your legal workspace.'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
