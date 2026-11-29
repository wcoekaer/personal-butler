import SwiftUI

struct AwarenessColorsLesson: View {
  @State private var model = ColorModel.four
  @State private var picked: Attention?
  var body: some View {
    Form {
      Picker("Practice model", selection: $model) {
        Text("Four colors").tag(ColorModel.four)
        Text("Five colors").tag(ColorModel.five)
      }.pickerStyle(.segmented)
      Text(
        model == .four
          ? "Cooper’s four colors describe your attention. Choose a state to rehearse."
          : "The five-color teaching model adds overwhelm. Choose a state to rehearse.")
      ForEach(Attention.allCases.filter { model == .five || $0 != .overwhelmed }, id: \.self) { a in
        Button {
          picked = a
        } label: {
          HStack {
            Label(a.rawValue, systemImage: a.icon)
            Spacer()
            AttentionColorLabel(attention: a)
          }
        }
      }
      if let picked {
        Section(picked.rawValue) {
          Text(Self.example(picked))
          Text("Practice only. Your live choice stays private on your phone.").font(.footnote)
        }
      }
    }.navigationTitle("Awareness colors").onChange(of: model) { _, _ in picked = nil }
  }
  static func example(_ a: Attention) -> String {
    switch a {
    case .elsewhere:
      return
        "You’re reading a message before a crossing. Finish it from a stationary spot clear of traffic."
    case .relaxed:
      return
        "You’ve found a usable exit and agreed on a meeting place. Put your phone away and enjoy the event."
    case .focused:
      return
        "Your usual entrance is closed. Ask reception which accessible route is available today."
    case .alert:
      return
        "You need immediate help. Use the appropriate emergency call or follow the current official instruction."
    case .overwhelmed:
      return "Choose one manageable action, such as showing staff a short request for help."
    }
  }
}

private struct PracticeOption {
  let action, consequence, next, followThrough: String
  init(_ action: String, _ consequence: String, _ next: String, _ followThrough: String) {
    self.action = action
    self.consequence = consequence
    self.next = next
    self.followThrough = followThrough
  }
}
private enum PracticeVisit: String, CaseIterable {
  case pickup = "Concert pickup changes"
  case clinic = "A step-free entrance closes"
  case festival = "Separated at a festival"
  var setup: String {
    switch self {
    case .pickup: return "You and Jules agreed to meet in the concert lobby before the show."
    case .clinic: return "You use a walker and normally enter the clinic through its courtyard."
    case .festival:
      return
        "Before entering the festival, you and a friend agreed to meet at the information tent if separated."
    }
  }
  var change: String {
    switch self {
    case .pickup:
      return "After the encore, the lobby closes. Your ride still has the old pickup point."
    case .clinic: return "The courtyard is closed today. A sign points to a set of stairs."
    case .festival:
      return
        "The crowd moves after the set and you lose sight of your friend. Mobile reception is patchy."
    }
  }
  var options: [PracticeOption] {
    switch self {
    case .pickup:
      return [
        .init(
          "Draft a new pickup message",
          "You propose the staffed ticket desk. Jules hasn’t replied yet.", "Check for agreement",
          "Jules replies and repeats the ticket desk. Both of you now have the same pickup point."),
        .init(
          "Call my ride", "Jules answers, but thinks you’re still inside the lobby.",
          "Repeat the new point together",
          "You both repeat the staffed ticket desk and agree where to meet."),
      ]
    case .clinic:
      return [
        .init(
          "Ask at reception", "Reception says the side entrance is step-free today.",
          "Ask where the route starts",
          "The receptionist describes the starting point and offers to meet you there."),
        .init(
          "Call the clinic",
          "The front desk answers. They ask which entrance you can currently see.",
          "Describe the courtyard sign",
          "The desk confirms a usable route from your location. You can decide whether to use it."),
      ]
    case .festival:
      return [
        .init(
          "Use the agreed landmark", "The information tent is open. Your friend hasn’t arrived.",
          "Ask the attendant for help",
          "The attendant explains where people can wait. You can stay at the agreed point while your friend arrives."
        ),
        .init(
          "Send a short update", "Your message is still waiting to send.",
          "Return to the agreed plan",
          "You can use the agreed meeting point if it is accessible and safe to reach. The message remains unconfirmed."
        ),
      ]
    }
  }
}

struct AwarenessDrills: View {
  var body: some View {
    List {
      Section("Fictional practice") {
        ForEach(PracticeVisit.allCases, id: \.self) { item in
          NavigationLink(item.rawValue) { BranchDrill(scene: item) }
        }
        NavigationLink("Practice the color models") { AwarenessColorsLesson() }
      }
    }.missionList().navigationTitle("Practice a change of plan")
  }
}
private struct BranchDrill: View {
  let scene: PracticeVisit
  @State private var started = false
  @State private var branch: Int?
  @State private var finished = false
  var body: some View {
    List {
      ConsolePanel(
        label: "Fictional practice", title: scene.rawValue, detail: scene.setup,
        symbol: "point.3.connected.trianglepath.dotted"
      ).panelRow()
      if !started {
        Button("See what changes") { started = true }
      } else {
        Section("What changed") { Text(scene.change) }
        if let branch {
          let option = scene.options[branch]
          Section(option.action) { Text(option.consequence) }
          if finished {
            Section("What happened next") { Text(option.followThrough) }
          } else {
            Button(option.next) { finished = true }
          }
          Button("Try another response") {
            self.branch = nil
            finished = false
          }
        } else {
          Section("Choose a response") {
            ForEach(scene.options.indices, id: \.self) { index in
              Button(scene.options[index].action) { branch = index }
            }
          }
        }
      }
    }.missionList().navigationTitle("Field drill").navigationBarTitleDisplayMode(.inline)
  }
}
