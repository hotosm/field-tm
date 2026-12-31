pragma Translator: FieldTM

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Particles
import QtQuick.Shapes

import org.qfield
import org.qgis

Item {
  id: fieldTM

  property var mainWindow: iface.mainWindow()
  property var featureListForm: iface.findItemByObjectName("featureForm")
  property var mapCanvas: iface.mapCanvas()
  property var mapCanvasContainer: iface.findItemByObjectName("mapCanvasContainer")
  property var busyOverlay: iface.findItemByObjectName("busyOverlay")
  property var locatorItem: iface.findItemByObjectName("locatorItem")

  property var qfieldSettings: iface.findItemByObjectName("qfieldSettings")
  property ProjectInfo projectInfo: iface.findItemByObjectName("projectInfo")

  property QFieldCloudConnection cloudConnection: iface.findItemByObjectName("cloudConnection")
  property QFieldCloudProjectsModel cloudProjectsModel: iface.findItemByObjectName("cloudProjectsModel")

  property bool outdated: false
  property bool reader: false
  property bool singleTaskMode: false

  property string currentUser: ""
  property string currentGroup: ""
  property var currentTask: undefined

  property var tasksLayer: qgisProject.mapLayersByName("tasks")[0];
  property var tasksEventsLayer: qgisProject.mapLayersByName("tasks_events")[0];

  property var surveyLayer: qgisProject.mapLayersByName("survey")[0];
  property var surveyEventsLayer: qgisProject.mapLayersByName("survey_events")[0];

  property string mainColor: "#d73f3f"

  // Skip-list uuids match what QField's PluginManager would assign if the user
  // installed the upstream version, so we don't create duplicate toolbar buttons.
  property var _companionPlugins: [
    {
      "uuid": "livefield",
      "source": Qt.resolvedUrl("./plugins/livefield/main.qml")
    },
    {
      "uuid": "qfield-next-theme-plugin",
      "source": Qt.resolvedUrl("./plugins/next-theme/main.qml")
    }
  ]
  property var _companionInstances: []

  Rectangle {
    id: fieldTMContainer
    parent: mapCanvasContainer
    visible: locatorItem.state === "off"
    anchors {
      top: parent.top
      left: parent.left
      right: parent.right
      topMargin: mainWindow.sceneTopMargin + 4
      leftMargin: mainWindow.sceneLeftMargin + 56
      rightMargin: mainWindow.sceneRightMargin + 56
    }

    Rectangle {
      id: informationContainer
      anchors {
        top: parent.top
        left: parent.left
        right: parent.right
        topMargin: 20
      }

      MouseArea {
        anchors.fill: parent
        onClicked: {
          // Avoid tap falling through
        }
      }

      height: fieldTM.currentTask === undefined ? informationLayout.childrenRect.height + 48 : 0
      Behavior on height {
        id: informationBehavior
        enabled: false

        PropertyAnimation {
          duration: 250
          easing.type: Easing.OutQuart
        }
      }

      gradient: Gradient {
        GradientStop { position: 0.0; color: QfTheme.darkTheme ? "#BB452727" : "#BBfdebef" }
        GradientStop { position: 1.0; color: Qt.rgba(QfTheme.controlBackgroundColor.r, QfTheme.controlBackgroundColor.g, QfTheme.controlBackgroundColor.b, 0.85) }
      }

      border.width: 1
      border.color: QfTheme.darkTheme ? "#452727" : "#fdebef"
      radius: 12
      clip: true

      ColumnLayout {
        id: informationLayout
        anchors {
          top: parent.top
          left: parent.left
          right: parent.right
          topMargin: 38
          leftMargin: 12
          rightMargin: 12
        }

        Text {
          Layout.fillWidth: true
          Layout.preferredHeight: text !== "" ? contentHeight : 0
          font: QfTheme.tipFont
          color: QfTheme.mainTextColor
          wrapMode: Text.WordWrap

          text: groupComboBox.count > 1 ? qsTranslate("FieldTM", "Pick your group to focus on a subset of tasks.") : ""
        }

        QfComboBox {
          id: groupComboBox
          Layout.fillWidth: true
          visible: count > 1

          model: ListModel {
            id: groupsModel
            ListElement {
              GroupName: ""
              GroupColour: ""
            }
          }

          popup.font: QfTheme.defaultFont
          popup.topMargin: mainWindow.sceneTopMargin
          popup.bottomMargin: mainWindow.sceneTopMargin

          textRole: "GroupName"
          valueRole: "GroupColour"

          delegate: ItemDelegate {
            width: groupComboBox.width
            height: 36
            leftPadding: 36
            text: GroupName
            font: QfTheme.defaultFont
            highlighted: groupComboBox.highlightedIndex === index

            Rectangle {
              visible: GroupColour !== ""
              anchors.left: parent.left
              anchors.leftMargin: 10
              anchors.verticalCenter: parent.verticalCenter
              width: 18
              height: 18
              radius: 9

              color: GroupColour
            }
          }

          contentItem: MenuItem {
            width: groupComboBox.width
            height: 36
            leftPadding: 36

            text: groupComboBox.currentText
            font: QfTheme.defaultFont

            Rectangle {
              visible: groupComboBox.currentValue !== ""
              anchors.left: parent.left
              anchors.leftMargin: 10
              anchors.verticalCenter: parent.verticalCenter
              width: 18
              height: 18
              radius: 9

              color: groupComboBox.currentValue
            }

            onClicked: groupComboBox.popup.open()
          }

          onCurrentIndexChanged: {
            let group = model.get(currentIndex).GroupName;
            if (fieldTM.currentGroup !== group) {
              fieldTM.currentGroup = group;
              if (group !== "") {
                taskIdComboBox.model = model.get(currentIndex).GroupTaskIds;
              } else {
                taskIdComboBox.model = taskIdsModel;
              }
              zoomToButton.click();
            }
          }
        }

        Text {
          Layout.fillWidth: true
          font: QfTheme.tipFont
          color: QfTheme.mainTextColor
          wrapMode: Text.WordWrap

          text: {
            if (fieldTM.reader) {
              return qsTranslate("FieldTM", "Pick a task item or tap on its area to view surveys.");
            }
            return qsTranslate("FieldTM", "Pick a task item or tap on its area to start surveying.");
          }
        }

        QfComboBox {
          id: taskIdComboBox

          ListModel {
            id: taskIdsModel
            ListElement {
              TaskId: 0
              TaskName: ""
            }
          }

          model: taskIdsModel

          Layout.fillWidth: true
          visible: count > 1

          popup.font: QfTheme.defaultFont
          popup.topMargin: mainWindow.sceneTopMargin
          popup.bottomMargin: mainWindow.sceneTopMargin
          font: QfTheme.defaultFont

          textRole: "TaskName"
          valueRole: "TaskId"

          onCurrentValueChanged: {
            if (currentValue != 0) {
              let it = QfLayerUtils.createFeatureIteratorFromExpression(fieldTM.tasksLayer, '"task_id" = \'' + currentValue + '\'');
              if (it.hasNext()) {
                fieldTM.currentTask = it.next();
                mainWindow.displayToast(qsTranslate("FieldTM", "Assigned task #%1").arg(fieldTM.currentTask.attribute("task_id")));
                zoomToButton.click();
              }
              delete it;
            }
          }
        }

        Text {
          Layout.fillWidth: true
          Layout.preferredHeight: text !== "" ? contentHeight : 0
          font: QfTheme.tipFont
          color: QfTheme.warningColor
          wrapMode: Text.WordWrap

          text: {
            if (fieldTM.outdated) {
              return qsTranslate("FieldTM", "Data sync occurred over half an hour ago, synchronizing is recommended.");
            }
            return "";
          }
        }
      }
    }

    Rectangle {
      anchors {
        top: parent.top
        left: parent.left
        right: parent.right
      }
      height: 48
      radius: 24
      color: QfTheme.toolButtonBackgroundColor

      Item {
        anchors.centerIn: parent
        implicitWidth: 60
        implicitHeight: 36
        transform: [Scale { xScale: 0.75; yScale: 0.75 }]

        Shape {
          ShapePath {
            strokeColor: "transparent"
            fillColor: fieldTM.mainColor
            PathSvg { path: "M 37.0266 20.775 C 37.0266 20.291 37.1298 19.859 37.3362 19.4862 C 37.541 19.1118 37.813 18.807 38.1506 18.5638 C 38.4866 18.3214 38.865 18.1374 39.2858 18.0134 C 39.705 17.8902 40.1274 17.8278 40.5538 17.8278 C 40.9786 17.8278 41.4026 17.8902 41.8234 18.0134 C 42.2418 18.1374 42.6202 18.3214 42.9562 18.5638 C 43.2946 18.807 43.5658 19.1118 43.7722 19.4862 C 43.9786 19.859 44.081 20.291 44.081 20.775 L 44.081 27.147 C 44.081 27.6414 43.9786 28.075 43.7722 28.4422 C 43.5658 28.811 43.2946 29.1142 42.9562 29.3574 C 42.6202 29.6014 42.2418 29.7862 41.8234 29.9086 C 41.4026 30.0318 40.9786 30.0934 40.5538 30.0934 C 40.1274 30.0934 39.705 30.0318 39.2858 29.9086 C 38.865 29.7862 38.4866 29.6014 38.1506 29.3574 C 37.813 29.1142 37.541 28.811 37.3362 28.4422 C 37.1298 28.075 37.0266 27.6414 37.0266 27.147 L 37.0266 20.775 M 39.0514 27.1502 C 39.0514 27.5654 39.2826 27.875 39.5658 28.0718 C 39.8474 28.2702 40.181 28.375 40.5658 28.375 C 40.949 28.375 41.2842 28.2702 41.5666 28.0718 C 41.8474 27.875 42.0082 27.5654 42.0082 27.1502 L 42.0082 20.7782 C 42.0082 20.3614 41.8474 20.0526 41.5666 19.8558 C 41.2842 19.6582 40.949 19.5254 40.5658 19.5254 C 40.181 19.5254 39.8474 19.6582 39.5658 19.8558 C 39.2826 20.0526 39.0514 20.3614 39.0514 20.7782 L 39.0514 27.1502 " }
          }
          ShapePath {
            strokeColor: "transparent"
            fillColor: fieldTM.mainColor
            PathSvg { path: "M 33.379 17.815 L 33.379 22.99 L 30.152 22.99 L 30.152 17.815 L 28.387 17.815 L 28.387 30.1 L 30.152 30.1 L 30.152 24.923 L 33.379 24.923 L 33.379 30.1 L 35.278 30.1 L 35.278 17.815 L 33.379 17.815 " }
          }
          ShapePath {
            strokeColor: "transparent"
            fillColor: fieldTM.mainColor
            PathSvg { path: "M 52.431 17.815 L 45.426 17.815 L 45.426 19.622 L 48.015 19.622 L 47.985 30.1 L 49.847 30.1 L 49.847 19.622 L 52.431 19.622 L 52.431 17.815 " }
          }
          ShapePath {
            strokeColor: "transparent"
            fillColor: fieldTM.mainColor
            PathSvg { path: "M 65.4234 28.7668 L 79.6794 28.7668 L 71.1554 19.1684 L 62.669 9.57 L 54.181 0.0004 L 11.5394 0.0004 L 20.0258 9.57 L 5.73784 9.57 L 14.2258 19.1684 L 14.2914 19.2332 L 0.00024 19.2332 L 8.52184 28.8316 L 17.013 38.43 L 25.5002 48.0004 L 68.1418 48.0004 L 59.6506 38.43 L 59.5882 38.3364 L 73.8786 38.3364 L 65.4234 28.7668 M 39.8394 39.9492 C 30.3186 39.9492 22.601 32.8084 22.601 24.0012 C 22.601 15.1908 30.3186 8.05 39.8394 8.05 C 49.361 8.05 57.0794 15.1908 57.0794 24.0012 C 57.0794 32.8084 49.361 39.9492 39.8394 39.9492 " }
          }
        }
      }

      RowLayout {
        width: parent.width
        height: parent.height
        spacing: 8

        QfToolButton {
          id: releaseButton
          round: true

          iconSource: fieldTM.currentTask !== undefined ? QfTheme.getThemeVectorIcon("ic_arrow_left_white_24dp") : QfTheme.getThemeVectorIcon("refresh_24dp")
          iconColor: "#000000"
          bgcolor: "#ffffff"
          padding: 0

          Layout.preferredWidth: 36
          Layout.preferredHeight: 36
          Layout.leftMargin: 8
          Layout.alignment: Qt.AlignVCenter
          visible: fieldTM.currentTask === undefined || !fieldTM.singleTaskMode

          onClicked: {
            if (fieldTM.currentTask !== undefined) {
              mainWindow.displayToast(qsTranslate("FieldTM", "Released task #%1").arg(fieldTM.currentTask.attribute("task_id")));
              fieldTM.currentTask = undefined;
            } else {
              fieldTM.busyOverlay.text = qsTranslate("FieldTM", "Synchronizing tasks");
              fieldTM.busyOverlay.showProgress = false;
              fieldTM.busyOverlay.state = "visible";
              synchronizeCloud();
            }
          }
        }

        QfToolButton {
          id: completeButton
          round: true

          iconSource: QfTheme.getThemeVectorIcon("ic_check_white_24dp")
          iconColor: "#000000"
          bgcolor: "#ffffff"
          padding: 0

          Layout.preferredWidth: 36
          Layout.preferredHeight: 36
          Layout.alignment: Qt.AlignVCenter
          visible: fieldTM.currentTask !== undefined && !fieldTM.reader

          onClicked: {
            if (fieldTM.currentTask !== undefined) {
              let eventFeature = QfFeatureUtils.createFeature(fieldTM.tasksEventsLayer);
              eventFeature.setAttribute("task_id", fieldTM.currentTask.attribute("task_id"));
              eventFeature.setAttribute("event_type", "status");
              eventFeature.setAttribute("event_value", "completed");
              eventFeature.setAttribute("user", fieldTM.currentUser);
              fieldTM.tasksEventsLayer.startEditing();
              QfLayerUtils.addFeature(fieldTM.tasksEventsLayer, eventFeature);
              fieldTM.tasksEventsLayer.commitChanges();
              pushToCloud();

              mainWindow.displayToast(qsTranslate("FieldTM", "Marked task #%1 as completed").arg(fieldTM.currentTask.attribute("task_id")));
              rewardEmitter.reward();

              if (!fieldTM.singleTaskMode) {
                fieldTM.currentTask = undefined;
              }
            }
          }
        }

        Item {
          Layout.fillWidth: true
        }

        QfToolButton {
          id: openFeaturesButton
          round: true

          iconSource: QfTheme.getThemeVectorIcon("ic_list_black_24dp")
          iconColor: "#000000"
          bgcolor: "#ffffff"
          padding: 0

          Layout.preferredWidth: 36
          Layout.preferredHeight: 36
          Layout.alignment: Qt.AlignVCenter
          visible: fieldTM.currentTask !== undefined

          onClicked: {
            let filterExpression = "intersects(@geometry, geom_from_wkt('"+fieldTM.currentTask.geometry.asWkt(8)+"'))"
            fieldTM.featureListForm.model.setFeatures(fieldTM.surveyLayer, filterExpression);
            featureListForm.extentController.zoomToAllFeatures();
          }
        }

        QfToolButton {
          id: zoomToButton
          round: true

          iconSource: QfTheme.getThemeVectorIcon("zoom_out_map_24dp")
          iconColor: "#000000"
          bgcolor: "#ffffff"
          padding: 0

          Layout.preferredWidth: 36
          Layout.preferredHeight: 36
          Layout.rightMargin: 8
          Layout.alignment: Qt.AlignVCenter

          onClicked: {
            let extent = undefined;
            if (fieldTM.currentTask !== undefined) {
              extent = QfGeometryUtils.reprojectRectangle(QfGeometryUtils.boundingBox(fieldTM.currentTask.geometry), fieldTM.tasksLayer.crs, mapCanvas.mapSettings.destinationCrs);
            } else if (fieldTM.currentGroup !== "") {
              let it = QfLayerUtils.createFeatureIteratorFromExpression(fieldTM.tasksLayer, '"assigned_group" = \'' + fieldTM.currentGroup + '\'');
              if (it.hasNext()) {
                let xMin = Number.MAX_VALUE;
                let xMax = -Number.MAX_VALUE;
                let yMin = Number.MAX_VALUE;
                let yMax = -Number.MAX_VALUE;
                while (it.hasNext()) {
                  const feature = it.next();
                  if (feature.geometry.isNull) {
                    continue;
                  }
                  const featureExtent = QfGeometryUtils.reprojectRectangle(QfGeometryUtils.boundingBox(feature.geometry), fieldTM.tasksLayer.crs, mapCanvas.mapSettings.destinationCrs);
                  if (featureExtent.xMinimum < xMin) {
                    xMin = featureExtent.xMinimum;
                  }
                  if (featureExtent.xMaximum > xMax) {
                    xMax = featureExtent.xMaximum;
                  }
                  if (featureExtent.yMinimum < yMin) {
                    yMin = featureExtent.yMinimum;
                  }
                  if (featureExtent.yMaximum > yMax) {
                    yMax = featureExtent.yMaximum;
                  }
                }
                const pMin = QfGeometryUtils.point(xMin, yMin);
                const pMax = QfGeometryUtils.point(xMax, yMax);
                extent = QfGeometryUtils.createRectangleFromPoints(pMin, pMax);
                console.log(extent.asWktPolygon());
              }
            }
            if (extent === undefined) {
              extent = QfGeometryUtils.reprojectRectangle(fieldTM.tasksLayer.extent(), fieldTM.tasksLayer.crs, mapCanvas.mapSettings.destinationCrs);
            }
            const scale = mapCanvas.mapSettings.computeScaleForExtent(extent, true);
            mapCanvas.jumpTo(extent.center, scale, -1, true);
          }
        }
      }
    }
  }

  ParticleSystem {
    id: rewardSystem
    parent: mapCanvasContainer
  }

  Emitter {
    id: rewardEmitter
    enabled: false
    parent: mapCanvasContainer
    anchors.top: parent.top
    anchors.horizontalCenter: parent.horizontalCenter
    width: 1; height: 1
    system: rewardSystem
    emitRate: 0
    lifeSpan: 1000
    lifeSpanVariation: 500
    size: 10
    endSize: 2
    velocity: AngleDirection {
      angle: 90; angleVariation: 55
      magnitude: 500; magnitudeVariation: 100
    }
    acceleration: PointDirection { y: 200 }

    function reward() {
      burst(100)
    }
  }

  ItemParticle {
    parent: mapCanvasContainer
    system: rewardSystem
    delegate: Rectangle {
      width: 10
      height: 10
      radius: 5
      color: "red"
    }
  }

  function pushToCloud() {
    if (fieldTM.cloudProjectsModel.currentProject && fieldTM.cloudProjectsModel.currentProject.status === QFieldCloudProject.Idle) {
      fieldTM.cloudProjectsModel.projectPush(fieldTM.cloudProjectsModel.currentProjectId, false);
    }
  }

  function synchronizeCloud() {
    if (fieldTM.cloudProjectsModel.currentProject && fieldTM.cloudProjectsModel.currentProject.status === QFieldCloudProject.Idle) {
      fieldTM.cloudProjectsModel.projectPush(fieldTM.cloudProjectsModel.currentProjectId, true);
    }
  }

  function checkOutdated() {
    if (fieldTM.cloudProjectsModel.currentProject && fieldTM.cloudProjectsModel.currentProject.status === QFieldCloudProject.Idle) {
      // If we last synchronized / downloaded the project over 30 min ago, we're outdated
      const lastLocalExportedAt = new Date(fieldTM.cloudProjectsModel.currentProject.lastLocalExportedAt);
      fieldTM.outdated = (Date.now() - lastLocalExportedAt.getTime()) / 1000 > 1800;
    } else {
      // Not being viewed in a cloud context
      fieldTM.outdated = false;
    }
  }

  function touchCurrentTask() {
    if (fieldTM.currentTask !== undefined && !fieldTM.reader) {
      let status = fieldTM.currentTask.attribute("tasks_status_value");
      if (status === undefined || status === "") {
        let eventFeature = QfFeatureUtils.createFeature(fieldTM.tasksEventsLayer);
        eventFeature.setAttribute("task_id", fieldTM.currentTask.attribute("task_id"));
        eventFeature.setAttribute("event_type", "status");
        eventFeature.setAttribute("event_value", "in_progress");
        eventFeature.setAttribute("user", fieldTM.currentUser);
        fieldTM.tasksEventsLayer.startEditing();
        QfLayerUtils.addFeature(fieldTM.tasksEventsLayer, eventFeature);
        fieldTM.tasksEventsLayer.commitChanges();
        pushToCloud();

        fieldTM.currentTask.setAttribute("tasks_status_value", "in_progress")
      }
    }
  }

  function touchSurveyFeature(surveyFeature) {
    if (surveyFeature !== undefined && !fieldTM.reader) {
      let eventFeature = QfFeatureUtils.createFeature(fieldTM.surveyEventsLayer);
      eventFeature.setAttribute("survey_uuid", surveyFeature.attribute("uuid"));
      eventFeature.setAttribute("event_type", "status");
      eventFeature.setAttribute("event_value", "mapped");
      eventFeature.setAttribute("user", fieldTM.currentUser);
      fieldTM.surveyEventsLayer.startEditing();
      QfLayerUtils.addFeature(fieldTM.surveyEventsLayer, eventFeature);
      fieldTM.surveyEventsLayer.commitChanges();
    }
  }

  function _isCompanionInstalled(uuid) {
    const apps = pluginManager.availableAppPlugins;
    if (!apps) {
      return false;
    }
    for (let i = 0; i < apps.length; ++i) {
      if (apps[i].uuid === uuid) {
        return true;
      }
    }
    return false;
  }

  function _instantiateCompanion(plugin, component) {
    const instance = component.createObject(fieldTM);
    if (instance) {
      _companionInstances.push(instance);
    } else {
      mainWindow.displayToast(qsTranslate("FieldTM", "Failed to load companion plugin: %1").arg(plugin.uuid));
    }
  }

  function loadCompanionPlugins() {
    for (let i = 0; i < _companionPlugins.length; ++i) {
      const plugin = _companionPlugins[i];
      // Upstream version already installed via the plugin manager - leave the user in control.
      if (_isCompanionInstalled(plugin.uuid)) {
        continue;
      }
      const component = Qt.createComponent(plugin.source);
      if (component.status === Component.Ready) {
        _instantiateCompanion(plugin, component);
      } else if (component.status === Component.Loading) {
        component.statusChanged.connect(function() {
          if (component.status === Component.Ready) {
            _instantiateCompanion(plugin, component);
          } else if (component.status === Component.Error) {
            mainWindow.displayToast(qsTranslate("FieldTM", "Failed to load companion plugin %1: %2").arg(plugin.uuid).arg(component.errorString()));
          }
        });
      } else {
        mainWindow.displayToast(qsTranslate("FieldTM", "Failed to load companion plugin %1: %2").arg(plugin.uuid).arg(component.errorString()));
      }
    }
  }

  Connections {
    id: cloudProjectConnection
    target: fieldTM.cloudProjectsModel.currentProject ? fieldTM.cloudProjectsModel.currentProject : null

    property bool downloadTriggered: false

    function onStatusChanged() {
      if (fieldTM.cloudProjectsModel.currentProject.status === QFieldCloudProject.Downloading) {
        cloudProjectConnection.downloadTriggered = true;
      } else if (fieldTM.cloudProjectsModel.currentProject.status === QFieldCloudProject.Idle) {
        if (cloudProjectConnection.downloadTriggered) {
          cloudProjectConnection.downloadTriggered = false;
          fieldTM.busyOverlay.state = "hidden";
        }
      }
    }

    function onLastLocalExportedAtChanged() {
      checkOutdated();
    }
  }

  Connections {
    id: surveyLayerConnection
    target: surveyLayer
    enabled: fieldTM.currentTask !== undefined

    function onCommittedFeaturesAdded(layerId, addedFeatures) {
      for (addedFeature of addedFeatures) {
        touchSurveyFeature(addedFeature);
      }
      touchCurrentTask();
    }

    function onCommittedAttributeValuesChanges(layerId, changedAttributesValues) {
      touchSurveyFeature(fieldTM.featureListForm.selection.focusedFeature);
      touchCurrentTask();
    }
  }

  onCurrentGroupChanged: {
    QfExpressionContextUtils.setProjectVariable(qgisProject ,"current_group", currentGroup);
    projectInfo.saveVariable("current_group", currentGroup);

    tasksLayer.triggerRepaint();
  }

  onCurrentTaskChanged: {
    if (currentTask != undefined) {
      QfExpressionContextUtils.setProjectVariable(qgisProject ,"current_task_id", currentTask.attribute("task_id"));
      projectInfo.saveVariable("current_task_id", currentTask.attribute("task_id"));
      // Hide tasks from identify while inside a task so taps land on buildings
      // without a disambiguation popup. Bit 0 = QgsMapLayer::Identifiable.
      tasksLayer.flags = tasksLayer.flags & ~1;
    } else {
      QfExpressionContextUtils.setProjectVariable(qgisProject ,"current_task_id", -1);
      projectInfo.saveVariable("current_task_id", -1);
      fieldTM.featureListForm.model.clear();
      tasksLayer.flags = tasksLayer.flags | 1;
      taskIdComboBox.currentIndex = 0;
    }

    tasksLayer.triggerRepaint();
  }

  Component.onCompleted: {
    // Adjust app-wide settings to increase user-friendlyness
    fieldTM.qfieldSettings.autoOpenFormSingleIdentify = true;
    fieldTM.qfieldSettings.autoZoomToIdentifiedFeature = true;

    fieldTM.currentUser = projectInfo.cloudUserInformation.username;
    fieldTM.reader = cloudProjectsModel.currentProject && cloudProjectsModel.currentProject.userRole === "reader";
    fieldTM.currentTask = undefined;

    const projectVariables = QfExpressionContextUtils.projectVariables(qgisProject);

    // Single-task projects open straight into their only task.
    let allTasksIt = QfLayerUtils.createFeatureIterator(fieldTM.tasksLayer);
    let firstTask = allTasksIt.hasNext() ? allTasksIt.next() : null;
    let hasSecondTask = allTasksIt.hasNext();
    delete allTasksIt;
    fieldTM.singleTaskMode = firstTask !== null && !hasSecondTask;

    if (fieldTM.singleTaskMode) {
      fieldTM.currentTask = firstTask;
    } else if ("current_task_id" in projectVariables && projectVariables["current_task_id"] !== -1) {
      let it = QfLayerUtils.createFeatureIteratorFromExpression(fieldTM.tasksLayer, '"task_id" = ' + projectVariables["current_task_id"]);
      if (it.hasNext()) {
        fieldTM.currentTask = it.next();
      }
      delete it;
    }
    informationBehavior.enabled = true;

    let it = QfLayerUtils.createFeatureIterator(fieldTM.tasksLayer);
    let taskIds = [];
    let assignedGroupNames = [];
    let assignedGroupColours = {}
    let assignedGroupTaskIds = {}
    while (it.hasNext()) {
      let taskFeature = it.next();
      const taskId = Number(taskFeature.attribute("task_id"));
      taskIds.push(taskId);
      const assignedGroupName = taskFeature.attribute("assigned_group");
      if (assignedGroupName != undefined && assignedGroupName != "") {
        if (assignedGroupNames.indexOf(assignedGroupName) == -1) {
          assignedGroupNames.push(assignedGroupName)
          assignedGroupTaskIds[assignedGroupName] = [{"TaskId": 0, "TaskName": ""}];
          assignedGroupColours[assignedGroupName] = taskFeature.attribute("colour");
        }
        assignedGroupTaskIds[assignedGroupName].push({"TaskId": taskId, "TaskName": qsTr("Task #%1").arg(taskId)});
      }
    }
    delete it;

    taskIds.sort((a, b) => { return a - b; });
    for(const taskId of taskIds) {
      taskIdsModel.append({"TaskId": taskId, "TaskName": qsTr("Task #%1").arg(taskId)});
    }
    assignedGroupNames.sort();
    for(const assignedGroupName of assignedGroupNames) {
      assignedGroupTaskIds[assignedGroupName].sort((a, b) => { return a.TaskId - b.TaskId; });
      groupsModel.append({
                           "GroupName":assignedGroupName,
                           "GroupTaskIds": assignedGroupTaskIds[assignedGroupName],
                           "GroupColour":assignedGroupColours[assignedGroupName]
                         });
    }

    if ("current_group" in projectVariables && assignedGroupNames.indexOf(projectVariables["current_group"]) > -1) {
      fieldTM.currentGroup = projectVariables["current_group"];
      groupComboBox.currentIndex = assignedGroupNames.indexOf(projectVariables["current_group"]) + 1;
      taskIdComboBox.model = assignedGroupTaskIds[fieldTM.currentGroup];
    } else {
      taskIdComboBox.model = taskIdsModel;
    }

    if (fieldTM.currentTask !== undefined) {
      const taskId = Number(fieldTM.currentTask.attribute("task_id"));
      const taskIdx = taskIdComboBox.indexOfValue(taskId);
      if (taskIdx > 0) {
        taskIdComboBox.currentIndex = taskIdx;
      }
    }

    const pointHandler = iface.findItemByObjectName("pointHandler");
    pointHandler.registerHandler("fieldTM", (point, type, interactionType) => {
                                   if (fieldTM.currentTask != undefined) {
                                     if (interactionType === "clicked" || interactionType === "pressedAndHold") {
                                       const tl = fieldTM.mapCanvas.mapSettings.screenToCoordinate(Qt.point(point.x - 6, point.y - 6));
                                       const br = fieldTM.mapCanvas.mapSettings.screenToCoordinate(Qt.point(point.x + 6, point.y + 6));
                                       const rectangle = QfGeometryUtils.reprojectRectangle(QfGeometryUtils.createRectangleFromPoints(tl, br), fieldTM.mapCanvas.mapSettings.destinationCrs, fieldTM.surveyLayer.crs);
                                       let it = QfLayerUtils.createFeatureIteratorFromRectangle(fieldTM.surveyLayer, rectangle);
                                       const hasFeature = it.hasNext();
                                       while (it.hasNext()) {
                                         const feature = it.next();
                                         if (QfGeometryUtils.geometryWithin(feature.geometry, fieldTM.currentTask.geometry) || QfGeometryUtils.geometryOverlaps(feature.geometry, fieldTM.currentTask.geometry) || (QfGeometryUtils.geometryIntersects !== undefined && QfGeometryUtils.geometryIntersects(feature.geometry, fieldTM.currentTask.geometry))) {
                                           delete it;
                                           return false;
                                         }
                                       }
                                       delete it;
                                       if (hasFeature) {
                                         mainWindow.displayToast(qsTranslate("FieldTM", "Feature(s) are outside of the current task"));
                                         return true;
                                       }
                                     }
                                     return false;
                                   }

                                   const tl = mapCanvas.mapSettings.screenToCoordinate(Qt.point(point.x - 4, point.y - 4));
                                   const br = mapCanvas.mapSettings.screenToCoordinate(Qt.point(point.x + 4, point.y + 4));
                                   const rectangle = QfGeometryUtils.reprojectRectangle(QfGeometryUtils.createRectangleFromPoints(tl, br), mapCanvas.mapSettings.destinationCrs, fieldTM.tasksLayer.crs);

                                   let it = QfLayerUtils.createFeatureIteratorFromRectangle(fieldTM.tasksLayer, rectangle);
                                   if (it.hasNext()) {
                                     fieldTM.currentTask = it.next();
                                     mainWindow.displayToast(qsTranslate("FieldTM", "Assigned task #%1").arg(fieldTM.currentTask.attribute("task_id")));
                                     zoomToButton.click();
                                   }
                                   return true;
                                 });

    checkOutdated();
    loadCompanionPlugins();
  }

  Component.onDestruction: {
    const pointHandler = iface.findItemByObjectName("pointHandler");
    pointHandler.deregisterHandler("fieldTM");
  }
}
