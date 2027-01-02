import QtCore
import QtQuick
import QtQuick.Controls
import QtWebSockets

import org.qfield.core
import org.qfield.gui
import org.qgis

// Opt-in live location sharing. Nothing is sent until the user explicitly
// enables sharing (persisted in Settings). A project variable
// `fieldtm_livefield_enabled` = false hides the plugin entirely.

Item {
  id: plugin

  property var mainWindow: iface.mainWindow()
  property var mapCanvas: iface.mapCanvas()
  property var positionSource: iface.findItemByObjectName('positionSource')
  property ProjectInfo projectInfo: iface.findItemByObjectName("projectInfo")

  property QFieldCloudProjectsModel cloudProjectsModel: iface.findItemByObjectName("cloudProjectsModel")

  readonly property string serverUrl: "wss://live.field.hotosm.org"
  property string userName: projectInfo && projectInfo.cloudUserInformation ? (projectInfo.cloudUserInformation.username || "") : ""
  property string groupToken: cloudProjectsModel && cloudProjectsModel.currentProject ? (cloudProjectsModel.currentProject.owner + "/" + cloudProjectsModel.currentProject.name) : ""

  property bool allowedByProject: true
  readonly property bool sharingEnabled: allowedByProject && liveFieldSettings.sharingEnabled

  Settings {
    id: liveFieldSettings
    category: "fieldtm_livefield"
    property bool sharingEnabled: false
  }

  function readProjectVariable() {
    try {
      const vars = QfExpressionContextUtils.projectVariables(qgisProject);
      const value = vars ? vars["fieldtm_livefield_enabled"] : undefined;
      if (value !== undefined && value !== null && value !== "") {
        plugin.allowedByProject = !(value === false || String(value).toLowerCase() === "false" || String(value) === "0");
      }
    } catch (e) {
      plugin.allowedByProject = true;
    }
  }

  function tryAutoConnect() {
    if (!sharingEnabled) {
      ws.active = false;
      return;
    }
    if (!userName || !groupToken) {
      ws.active = false;
      return;
    }
    if (ws.active || ws.status === WebSocket.Open) {
      ws.active = false;
    }
    if (ws.url != serverUrl) {
      ws.url = serverUrl;
    }
    ws.active = true;
  }

  function stopSharing() {
    liveFieldSettings.sharingEnabled = false;
    ws.active = false;
    devicesModel.clear();
  }

  onUserNameChanged: tryAutoConnect()
  onGroupTokenChanged: tryAutoConnect()

  Component.onCompleted: {
    readProjectVariable();
    if (allowedByProject) {
      tryAutoConnect();
    }
    iface.addItemToPluginsToolbar(pluginButton);
  }

  Dialog {
    id: consentDialog
    title: qsTr("Share live location?")
    focus: true
    font: QfTheme.defaultFont
    parent: mainWindow.contentItem
    standardButtons: Dialog.Ok | Dialog.Cancel

    width: Math.min(mainWindow.width - 60, 480)
    x: (mainWindow.width - width) / 2
    y: (mainWindow.height - height) / 2

    Label {
      width: parent.width
      font: QfTheme.defaultFont
      color: QfTheme.mainTextColor
      wrapMode: Text.WordWrap
      text: qsTr("LiveField sends your QFieldCloud username, GPS position, speed and heading about once per second to %1. Everyone else sharing in this project can see you on their map while you share. You can stop at any time from this button.").arg(plugin.serverUrl)
    }

    onAccepted: {
      liveFieldSettings.sharingEnabled = true;
      if (!plugin.userName || !plugin.groupToken) {
        mainWindow.displayToast(qsTr("LiveField: waiting for QFieldCloud project to load"));
      } else {
        plugin.tryAutoConnect();
      }
    }

    Component.onCompleted: {
      standardButton(Dialog.Ok).text = qsTr("Start sharing");
    }
  }

  Connections {
    target: positionSource

    property real lastPush: 0
    function onPositionInformationChanged() {
      if (plugin.sharingEnabled && ws.status == WebSocket.Open && Date.now() - lastPush > 1000) {
        ws.sendPosition();
        lastPush = Date.now();
      }
    }
  }

  ListModel {
    id: devicesModel
  }

  Repeater {
    parent: mapCanvas

    model: devicesModel

    QfLocationMarker {
      visible: deviceKey != ws.deviceKey && lon != "NaN" && lat != "NaN"

      mapSettings: mapCanvas.mapSettings

      color: userColor

      location: QfGeometryUtils.reprojectPoint(QfGeometryUtils.point(lon, lat), QfCoordinateReferenceSystemUtils.wgs84Crs(), mapCanvas.mapSettings.destinationCrs)
      direction: deviceDirection !== "NaN" ? deviceDirection : -1
      speed: deviceSpeed !== "NaN" ? deviceSpeed : -1
    }
  }

  Dialog {
    id: detailsDialog
    title: qsTr("Details")
    focus: true
    font: QfTheme.defaultFont
    parent: mainWindow.contentItem
    standardButtons: Dialog.Ok | Dialog.Close

    width: Math.min(mainWindow.width - 60, 480)
    x: (mainWindow.width - width) / 2
    y: (mainWindow.height - height) / 2

    Column {
      width: parent.width
      spacing: 5

      Label {
        width: parent.width
        font: QfTheme.strongFont
        color: QfTheme.mainTextColor
        text: qsTr("Group")
      }

      Row {
        width: parent.width
        spacing: 5

        Label {
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - 58
          font: QfTheme.defaultFont
          color: QfTheme.mainTextColor
          wrapMode: Text.Wrap
          text: ws.groupKey
        }

        QfToolButton {
          anchors.verticalCenter: parent.verticalCenter
          round: true
          iconSource: QfTheme.getThemeVectorIcon("ic_copy_black_24dp")
          iconColor: QfTheme.mainTextColor
          bgcolor: "transparent"

          onClicked: {
            platformUtilities.copyTextToClipboard(ws.groupKey);
          }
        }
      }

      Label {
        width: parent.width
        font: QfTheme.strongFont
        color: QfTheme.mainTextColor
        text: qsTr("Users")
      }

      ScrollView {
        leftPadding: 0
        rightPadding: 0
        topPadding: 0
        bottomPadding: 0
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical: QfScrollBar {
        }
        width: parent.width
        height: Math.min(devicesContainer.height, (mainWindow.height - 200) / 2)
        contentWidth: parent.width
        contentHeight: devicesContainer.height
        clip: true

        Column {
          id: devicesContainer
          width: parent.width
          height: childrenRect.height
          spacing: 5

          Repeater {
            id: devicesRepeater
            model: devicesModel

            width: parent.width

            Row {
              width: parent.width
              spacing: 10

              Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                color: userColor
                width: 24
                height: 24
                radius: width / 2
              }

              Label {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - 92
                font: QfTheme.defaultFont
                color: QfTheme.mainTextColor
                wrapMode: Text.WordWrap
                text: userName
              }

              QfToolButton {
                width: 48
                height: 48
                enabled: lon != "NaN" && lat != "NaN"
                iconSource: QfTheme.getThemeVectorIcon("ic_view_black_24dp")
                iconColor: enabled ? QfTheme.mainTextColor : QfTheme.mainTextDisabledColor

                onClicked: {
                  const point = QfGeometryUtils.reprojectPoint(QfGeometryUtils.point(lon, lat), QfCoordinateReferenceSystemUtils.wgs84Crs(), mapCanvas.mapSettings.destinationCrs);
                  mapCanvas.mapSettings.center = point;
                }
              }
            }
          }
        }
      }

      Row {
        width: parent.width
        spacing: 10

        QfTextField {
          id: messageInput
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - 58
          font: QfTheme.defaultFont
          placeholderText: "Broadcast message content"
        }

        QfToolButton {
          round: true
          iconSource: "send.svg"
          iconColor: QfTheme.mainTextColor
          bgcolor: "transparent"

          onClicked: {
            let messageContent = messageInput.text.trim().replace(/\"/g, "'");
            if (messageContent !== '') {
              const message =  "{\"type\": \"message\"" +
                  ", \"content\": \"" + messageContent + "\"" +
                  "}";
              ws.sendTextMessage(message);
            }
          }
        }
      }
    }

    onAccepted: {
      plugin.stopSharing();
    }

    Component.onCompleted: {
      standardButton(Dialog.Ok).text = qsTr("Stop sharing");
    }
  }

  Timer {
    id: wsReconnectTimer

    property int reconnectAttemptCount: 0

    interval: 500
    repeat: false

    onTriggered: {
      reconnectAttemptCount++;

      ws.active = false;
      ws.active = true;
    }
  }

  WebSocket {
    id: ws
    active: false
    url: plugin.serverUrl

    property string groupKey: ''
    property string deviceKey: ''

    function sendPosition() {
      const message = "{\"type\": \"position\"" +
          ", \"lat\": \"" + positionSource.positionInformation.latitude + "\"" +
          ", \"lon\": \"" + positionSource.positionInformation.longitude + "\"" +
          ", \"speed\": \"" + positionSource.positionInformation.speed + "\"" +
          ", \"dir\": \"" + positionSource.positionInformation.direction + "\"" +
          "}";
      ws.sendTextMessage(message);
    }

    onErrorStringChanged: (errorString) => {
      if (errorString !== '' && plugin.sharingEnabled) {
        iface.logMessage('LiveField WebSocket error: ' + errorString);
      }
    }

    onStatusChanged: (status) => {
                       if (status === WebSocket.Open) {
                         wsReconnectTimer.reconnectAttemptCount = 0;
                         sendTextMessage("{\"type\": \"join\", \"user\": \"" + plugin.userName + "\", \"group\": \"" + plugin.groupToken + "\"}");
                         sendPosition();
                       } else if ((status === WebSocket.Close && ws.errorString !== "") || status === WebSocket.Error) {
                         if (wsReconnectTimer.reconnectAttemptCount < 10) {
                           wsReconnectTimer.start();
                         }
                       }
                     }

    onTextMessageReceived: (message) => {
                             let event = JSON.parse(message);
                             if (event["type"] === "created" || event["type"] === "joined") {
                               groupKey = event["group"];
                               deviceKey = event["device"];

                               sendPosition();
                             } else if (event["type"] === "message") {
                               const devicesCount = devicesModel.count;
                               for (let i = 0; i < devicesCount; i++) {
                                 const item = devicesModel.get(i);
                                 if (item.deviceKey === event["device"]) {
                                   mainWindow.displayToast(item.userName + ": " + event["content"]);
                                   platformUtilities.vibrate(500);
                                 }
                               }
                             } else if (event["type"] === "positions") {
                               let devicesHandled = [];
                               let devicesGone = 0;

                               let devicesCount = devicesModel.count;
                               for (let i = 0; i < devicesCount; i++) {
                                 let item = devicesModel.get(i - devicesGone);
                                  if (event["devices"][item.deviceKey] !== undefined) {
                                    devicesHandled.push(item.deviceKey);
                                    item.lat = event["devices"][item.deviceKey]["lat"];
                                    item.lon = event["devices"][item.deviceKey]["lon"];
                                    item.deviceSpeed = event["devices"][item.deviceKey]["speed"];
                                    item.deviceDirection = event["devices"][item.deviceKey]["dir"];
                                  } else {
                                    devicesModel.remove(i);
                                    devicesGone++;
                                  }
                               }

                               for (let dK in event["devices"]) {
                                 if (devicesHandled.indexOf(dK) == -1) {
                                   devicesModel.append({ "deviceKey": dK,
                                                         "userName": event["devices"][dK]["user_name"],
                                                         "userColor": event["devices"][dK]["user_color"],
                                                         "lat": event["devices"][dK]["lat"],
                                                         "lon": event["devices"][dK]["lon"],
                                                         "deviceSpeed": event["devices"][dK]["speed"],
                                                         "deviceDirection": event["devices"][dK]["dir"],
                                                       });
                                 }
                               }
                             }
                           }
  }

  QfToolButton {
    id: pluginButton
    iconSource: 'icon.svg'
    iconColor: ws.status == WebSocket.Open ? QfTheme.mainColor : "white"
    bgcolor: QfTheme.darkGray
    round: true

    onClicked: {
      if (ws.status == WebSocket.Open) {
        detailsDialog.open();
      } else if (!plugin.sharingEnabled) {
        consentDialog.open();
      } else {
        if (!plugin.userName || !plugin.groupToken) {
          mainWindow.displayToast(qsTr("LiveField: waiting for QFieldCloud project to load"));
        } else {
          plugin.tryAutoConnect();
        }
      }
    }
  }
}
