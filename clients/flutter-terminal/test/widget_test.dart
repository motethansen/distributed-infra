import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:agent_terminal/main.dart';

void main() {
  testWidgets('app starts on the chat screen', (WidgetTester tester) async {
    SharedPreferences.setMockInitialValues({});
    await tester.pumpWidget(const AgentTerminalApp());
    await tester.pumpAndSettle();

    expect(find.byType(TextField), findsWidgets);
  });
}
